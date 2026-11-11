"""Inserted segments are translated with their neighbours as context."""

import pytest
from conftest import FakeOllama
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.memory import store
from engine.memory.store import Character
from engine.translator.prompts import build_messages, format_surroundings


@pytest.fixture
def env(tmp_path):
    dbp = tmp_path / "n.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    store.add(conn, Character(pid, "Sunny", "صني", "male"))
    conn.close()
    fake = FakeOllama()
    with TestClient(create_app(Settings(db_path=dbp), transport=fake.transport)) as c:
        ch = c.post(f"/projects/{pid}/chapters", json={"title": "C", "sections": [
            "Sunny smiled.", "It was late.", "The rain fell.", "Night came.", "The end."
        ]}).json()  # fmt: skip
        c.post(f"/chapters/{ch['id']}/translate", params={"extract": False, "summarize": False})
        yield c, fake, ch["id"]


def segs(c, chapter_id):
    return c.get(f"/chapters/{chapter_id}").json()["segments"]


def test_inserted_segment_gets_neighbours_and_their_memory(env):
    c, fake, chapter_id = env
    first = segs(c, chapter_id)[0]
    c.post(f"/chapters/{chapter_id}/segments",
           json={"source_text": "He looked away.", "after_segment_id": first["id"]})  # fmt: skip
    fake.requests.clear(), fake.user_messages.clear(), fake.system_prompts.clear()
    c.post(f"/chapters/{chapter_id}/translate", params={"extract": False, "summarize": False})

    assert fake.requests == [["He looked away."]]
    user = fake.user_messages[0]
    assert "سياق للفهم فقط" in user
    assert "الفقرة السابقة: Sunny smiled." in user
    assert "وترجمتها المعتمدة: AR(Sunny smiled.)" in user
    assert "الفقرة التالية: It was late." in user
    assert user.index("سياق للفهم فقط") < user.index("[[1]]")  # context before the text
    # "Sunny" appears only in the neighbour, yet his memory (gender) is injected
    assert "Sunny ← صني — ذكر" in fake.system_prompts[0]


def test_far_apart_insertions_are_translated_separately(env):
    c, fake, chapter_id = env
    s = segs(c, chapter_id)
    c.post(
        f"/chapters/{chapter_id}/segments",
        json={"source_text": "New A.", "after_segment_id": s[0]["id"]},
    )
    c.post(
        f"/chapters/{chapter_id}/segments",
        json={"source_text": "New B.", "after_segment_id": s[3]["id"]},
    )
    fake.requests.clear(), fake.user_messages.clear()
    c.post(f"/chapters/{chapter_id}/translate", params={"extract": False, "summarize": False})
    assert fake.requests == [["New A."], ["New B."]]
    assert "الفقرة السابقة: Night came." in fake.user_messages[1]
    assert "الفقرة التالية: The end." in fake.user_messages[1]


def test_single_segment_retranslation_uses_neighbours(env):
    c, fake, chapter_id = env
    middle = segs(c, chapter_id)[2]
    fake.user_messages.clear()
    assert c.post(f"/segments/{middle['id']}/translate").status_code == 200
    assert "الفقرة السابقة: It was late." in fake.user_messages[0]
    assert "الفقرة التالية: Night came." in fake.user_messages[0]


def test_prompt_without_neighbours_is_unchanged_and_long_ones_are_clipped():
    assert format_surroundings(None, None, None) == ""
    plain = build_messages(["A."])[1]["content"]
    assert "سياق" not in plain
    long = "word " * 300
    block = format_surroundings(long, None, None)
    assert block.endswith(" …") and len(block) < 600
