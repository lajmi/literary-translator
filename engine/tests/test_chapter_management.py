"""Project chapter table, text chapters, adding/deleting segments, soft delete."""

import pytest
from conftest import FakeOllama
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.translator.segmenter import segment_chapter


@pytest.fixture
def env(tmp_path):
    dbp = tmp_path / "c.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    conn.close()
    fake = FakeOllama()
    with TestClient(create_app(Settings(db_path=dbp), transport=fake.transport)) as c:
        yield c, fake, pid, dbp


def sources(c, chapter_id):
    return [s["source_text"] for s in c.get(f"/chapters/{chapter_id}").json()["segments"]]


def test_text_chapter_section_by_section(env):
    c, _, pid, _ = env
    sections = ["First paragraph.", "  ", "Second paragraph.\n\n“Third,” she said.", "Fourth."]
    r = c.post("/chapters/text", json={"project_id": pid, "title": "الفصل 1", "sections": sections})
    assert r.status_code == 201, r.text
    ch = r.json()
    assert (ch["title"], ch["segment_count"]) == ("الفصل 1", 4)
    segs = c.get(f"/chapters/{ch['id']}").json()["segments"]
    assert [(s["position"], s["kind"], s["status"]) for s in segs] == [
        (0, "narration", "pending"),
        (1, "narration", "pending"),
        (2, "dialogue", "pending"),
        (3, "narration", "pending"),
    ]
    assert (
        c.post(
            "/chapters/text", json={"project_id": pid, "title": "x", "sections": [" "]}
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/chapters/text", json={"project_id": pid, "title": "", "sections": ["a"]}
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/chapters/text", json={"project_id": 99, "title": "x", "sections": ["a"]}
        ).status_code
        == 404
    )


def test_chapter_table_has_dates_and_delete_hides_but_keeps_history(env):
    c, _, pid, dbp = env
    one = c.post(
        "/chapters/text", json={"project_id": pid, "title": "C1", "sections": ["A.", "B."]}
    ).json()
    two = c.post(
        "/chapters/text", json={"project_id": pid, "title": "C2", "sections": ["C."]}
    ).json()
    chapters = c.get(f"/projects/{pid}/progress").json()["chapters"]
    assert [ch["title"] for ch in chapters] == ["C1", "C2"]
    assert all(len(ch["created_at"]) == 19 for ch in chapters)  # "YYYY-MM-DD HH:MM:SS"

    seg = c.get(f"/chapters/{one['id']}").json()["segments"][0]["id"]
    c.patch(f"/segments/{seg}", json={"final_text": "أ."})
    assert c.get("/continue").json()["chapter_id"] == one["id"]

    assert c.delete(f"/chapters/{one['id']}").status_code == 204
    assert [ch["title"] for ch in c.get(f"/projects/{pid}/progress").json()["chapters"]] == ["C2"]
    assert c.get(f"/chapters/{one['id']}").status_code == 404
    assert c.post(f"/chapters/{one['id']}/translate").status_code == 404
    assert c.get("/continue").json() is None  # the only edit was in the hidden chapter
    assert c.delete(f"/chapters/{one['id']}").status_code == 404
    assert c.get(f"/projects/{pid}/progress").json()["segments_total"] == 1

    conn = db.connect(dbp)  # rows and history are still there for Phase 5
    assert conn.execute(
        "SELECT deleted_at IS NOT NULL FROM chapters WHERE id = ?", (one["id"],)
    ).fetchone()[0]
    assert [r.after for r in db.list_revisions(conn, seg)] == ["أ."]
    assert db.previous_chapter(conn, two["id"]) is None  # hidden chapter is skipped
    conn.close()


def test_add_segments_anywhere(env):
    c, _, pid, _ = env
    ch = c.post(
        "/chapters/text", json={"project_id": pid, "title": "C", "sections": ["A.", "C."]}
    ).json()
    a, _ = c.get(f"/chapters/{ch['id']}").json()["segments"]
    r = c.post(
        f"/chapters/{ch['id']}/segments", json={"source_text": "B.", "after_segment_id": a["id"]}
    )
    assert r.status_code == 201 and r.json()["status"] == "pending"
    c.post(f"/chapters/{ch['id']}/segments", json={"source_text": "D."})
    c.post(
        f"/chapters/{ch['id']}/segments",
        json={"source_text": "“Start,” he said.", "at_start": True},
    )
    assert sources(c, ch["id"]) == ["“Start,” he said.", "A.", "B.", "C.", "D."]
    segs = c.get(f"/chapters/{ch['id']}").json()["segments"]
    assert [s["position"] for s in segs] == [0, 1, 2, 3, 4] and segs[0]["kind"] == "dialogue"

    assert c.post(f"/chapters/{ch['id']}/segments", json={"source_text": " "}).status_code == 422
    assert (
        c.post(
            f"/chapters/{ch['id']}/segments", json={"source_text": "x", "after_segment_id": 999}
        ).status_code
        == 422
    )
    assert c.post("/chapters/999/segments", json={"source_text": "x"}).status_code == 404


def test_delete_segment_hides_it_everywhere_but_keeps_history(env):
    c, fake, pid, dbp = env
    ch = c.post(
        "/chapters/text", json={"project_id": pid, "title": "C", "sections": ["A.", "B.", "C."]}
    ).json()
    a, b, _ = c.get(f"/chapters/{ch['id']}").json()["segments"]
    c.patch(f"/segments/{b['id']}", json={"final_text": "ب."})
    assert c.delete(f"/segments/{b['id']}").status_code == 204
    assert sources(c, ch["id"]) == ["A.", "C."]
    assert c.get(f"/segments/{b['id']}/revisions").status_code == 404
    assert c.patch(f"/segments/{b['id']}", json={"status": "approved"}).status_code == 404
    assert c.delete(f"/segments/{b['id']}").status_code == 404
    assert c.get(f"/projects/{pid}/progress").json()["segments_total"] == 2

    # a new segment after A goes between A and C; the hidden one keeps its place
    c.post(
        f"/chapters/{ch['id']}/segments", json={"source_text": "B2.", "after_segment_id": a["id"]}
    )
    assert sources(c, ch["id"]) == ["A.", "B2.", "C."]
    # inserting after a hidden segment is refused
    r = c.post(
        f"/chapters/{ch['id']}/segments", json={"source_text": "x", "after_segment_id": b["id"]}
    )
    assert r.status_code == 422

    # translation never sends hidden segments
    c.post(f"/chapters/{ch['id']}/translate", params={"extract": False, "summarize": False})
    assert "B." not in [p for req in fake.requests for p in req]
    conn = db.connect(dbp)
    assert [r.after for r in db.list_revisions(conn, b["id"])] == ["ب."]
    conn.close()


def test_segments_from_sections_numbering():
    from engine.translator.segmenter import segments_from_sections

    segs = segments_from_sections(["One.\n\nTwo.", "Three."])
    assert [(s.index, s.text) for s in segs] == [(0, "One."), (1, "Two."), (2, "Three.")]
    assert segment_chapter("One.") and segments_from_sections([]) == []
