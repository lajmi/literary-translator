import pytest
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.memory import store
from engine.memory.store import Character
from engine.translator.segmenter import segment_chapter


@pytest.fixture
def client(tmp_path, transport):
    dbp = tmp_path / "api.db"
    conn = db.connect(dbp)
    a = db.create_project(conn, "Shadow Slave").id
    b = db.create_project(conn, "Other").id
    db.create_chapter(conn, a, "C1", segment_chapter("Sunny shrugged.\n\nThe Awakened came."))
    store.add(conn, Character(a, "Nephis", "نيفيس", "female", status="suggested"))
    store.add(conn, Character(b, "Secret", "سر", "male"))
    conn.close()
    with TestClient(create_app(Settings(db_path=dbp), transport=transport)) as c:
        yield c, a, b


def test_crud_and_isolation(client):
    c, a, b = client
    r = c.post(f"/projects/{a}/memory/characters", json={
        "name_en": "Sunny", "name_ar": "صني", "gender": "male",
        "aliases": [{"en": "Sunless", "ar": "صنلس"}],
    })  # fmt: skip
    assert r.status_code == 201, r.text
    sunny = r.json()
    assert sunny["aliases"] == [{"en": "Sunless", "ar": "صنلس"}] and sunny["kind"] == "characters"

    r = c.patch(f"/projects/{a}/memory/characters/{sunny['id']}", json={"name_ar": "سَني"})
    assert r.json()["name_ar"] == "سَني"
    assert [x["name_en"] for x in c.get(f"/projects/{a}/memory/characters").json()] == [
        "Nephis",
        "Sunny",
    ]
    assert (
        c.get(f"/projects/{a}/memory/characters", params={"status": "approved"}).json()[0][
            "name_en"
        ]
        == "Sunny"
    )

    # project B's entry is invisible and untouchable through project A
    secret_id = c.get(f"/projects/{b}/memory/characters").json()[0]["id"]
    assert (
        c.patch(f"/projects/{a}/memory/characters/{secret_id}", json={"name_ar": "x"}).status_code
        == 404
    )
    assert c.delete(f"/projects/{a}/memory/characters/{secret_id}").status_code == 404
    assert c.get(f"/projects/{b}/memory/characters").json()[0]["name_ar"] == "سر"

    assert c.delete(f"/projects/{a}/memory/characters/{sunny['id']}").status_code == 204
    assert c.post(f"/projects/{a}/memory/characters", json={"name_en": "X"}).status_code == 422
    assert c.post(f"/projects/{a}/memory/glossary", json={"term_en": "A", "term_ar": "ب",
                  "category": "weapon"}).status_code == 422  # fmt: skip
    assert c.get("/projects/99/memory/glossary").status_code == 404
    assert c.get(f"/projects/{a}/memory/monsters").status_code == 422


def test_global_scope_and_effective(client):
    c, a, _ = client
    shrug = {"phrase_en": "shrugged", "phrase_ar": "هزّ كتفيه", "variants": ["shrug", "shrugs"]}
    assert c.post("/memory/global/phrasebook", json=shrug).status_code == 201
    c.post(
        f"/projects/{a}/memory/phrasebook", json={"phrase_en": "shrugged", "phrase_ar": "رفع كتفيه"}
    )
    eff = c.get(f"/projects/{a}/memory/phrasebook", params={"effective": True}).json()
    assert [p["phrase_ar"] for p in eff] == ["رفع كتفيه"]
    assert c.get("/memory/global/characters").status_code == 422  # no global characters
    g = c.get("/memory/global/phrasebook").json()[0]
    # a global entry cannot be edited through a project URL
    assert (
        c.patch(f"/projects/{a}/memory/phrasebook/{g['id']}", json={"phrase_ar": "x"}).status_code
        == 404
    )
    assert c.patch(f"/memory/global/phrasebook/{g['id']}", json={"variants": ["shrugging"]}).json()[
        "variants"
    ] == ["shrugging"]


def test_suggestions_approve_reject(client):
    c, a, b = client
    sugg = c.get(f"/projects/{a}/memory/suggestions").json()
    sid = sugg["characters"][0]["sid"]
    assert sid.startswith("c")
    r = c.post(
        f"/projects/{a}/memory/suggestions/{sid}/approve", json={"ar": "نيفيس", "gender": "female"}
    )
    assert r.json()["status"] == "approved"
    assert c.get(f"/projects/{a}/memory/suggestions").json() == {"characters": [], "glossary": []}
    # cannot approve another project's entry through this project
    secret = c.get(f"/projects/{b}/memory/characters").json()[0]["id"]
    assert c.post(f"/projects/{a}/memory/suggestions/c{secret}/reject").status_code == 404
    assert c.post(f"/projects/{a}/memory/suggestions/zz/reject").status_code == 404


def test_csv_endpoints(client, tmp_path):
    c, a, b = client
    r = c.get(f"/projects/{a}/memory/characters/export.csv")
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf") and "Nephis" in r.text
    path = tmp_path / "c.csv"
    path.write_bytes(r.content)
    assert c.post(f"/projects/{b}/memory/characters/import", json={"path": str(path)}).json() == {
        "added": 1, "updated": 0
    }  # fmt: skip
    bad = tmp_path / "bad.csv"
    bad.write_text("name_en,name_ar,gender\nX,س,robot\n", encoding="utf-8")
    r = c.post(f"/projects/{b}/memory/characters/import", json={"path": str(bad)})
    assert r.status_code == 422 and "line 2" in r.json()["detail"]["errors"][0]


def test_context_endpoint(client):
    c, a, _ = client
    c.post(f"/projects/{a}/memory/glossary", json={"term_en": "Awakened", "term_ar": "المستيقظ"})
    r = c.get("/chapters/1/context").json()
    assert r["batches"] == 1 and r["positions"] == [0, 1]
    assert "Awakened ← المستيقظ" in r["text"] and r["tokens"] > 0 and r["budget"] == 800
    assert c.get("/chapters/1/context", params={"batch": 5}).status_code == 422
    assert c.get("/chapters/1/summary").status_code == 404
