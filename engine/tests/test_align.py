"""A chapter added with the user's own translation: split, align, approve."""

import pytest
from conftest import fake_ollama
from fastapi.testclient import TestClient

from engine import db
from engine.align import align, dice, grams, split_reference
from engine.api import create_app
from engine.config import Settings
from engine.memory import learning

EN = [
    "Sunny walked into the old police station before dawn.",
    "The old policeman looked up from his desk and frowned.",
    '"You are late," he said.',
    "Rain kept falling over the city for three long days.",
    "Nobody in the district remembered a storm like it.",
]
DRAFT = [
    "دخل ساني مركز الشرطة القديم قبل الفجر.",
    "رفع الشرطي العجوز رأسه عن مكتبه وعبس.",
    "«لقد تأخرت»، قال.",
    "استمر المطر في الهطول على المدينة ثلاثة أيام طويلة.",
    "لم يتذكر أحد في الحي عاصفة مثلها.",
]
MINE = [
    "دخل ساني إلى مركز الشرطة العتيق قبيل الفجر.",
    "رفع الشرطي العجوز بصره عن مكتبه عابسًا.",
    "قال: «تأخرتَ».",
    "ظل المطر يهطل على المدينة ثلاثة أيام طوال.",
    "لم يذكر أحد في الحي عاصفة كهذه.",
]


def refs_of(rows):
    return [r.refs for r in rows]


def test_split_reference_blank_lines_or_one_per_line():
    assert split_reference("أ\nب\n\nج") == ["أ ب", "ج"]
    assert split_reference("أ\r\nب\n  \nج\n") == ["أ ب", "ج"]
    assert split_reference(" أ \nب\n\n") == ["أ", "ب"]


def test_similarity_ignores_diacritics():
    assert dice(grams("الشُّرطيُّ"), grams("الشرطي")) == 1.0
    assert dice(grams(""), grams("الشرطي")) == 0.0


def test_one_to_one():
    rows = align(EN, DRAFT, MINE)
    assert refs_of(rows) == [(0,), (1,), (2,), (3,), (4,)]
    assert all(r.similarity and r.similarity > 0.3 for r in rows)


def test_merged_split_and_missing_paragraphs_with_drafts():
    mine = [
        MINE[0] + " " + MINE[1],  # two English paragraphs in one
        # MINE[2] left out
        "ظل المطر يهطل على المدينة،",  # one English paragraph in two
        "ثلاثة أيام طوال.",
        MINE[4],
    ]
    rows = align(EN, DRAFT, mine)
    assert refs_of(rows) == [(0,), (), (), (1, 2), (3,)]
    assert [r.doubt for r in rows][:3] == [True, True, True]  # worth a look


def test_scene_breaks_match_each_other():
    en = [EN[0], "* * *", EN[1], EN[2]]
    drafts = [DRAFT[0], "* * *", DRAFT[1], DRAFT[2]]
    assert refs_of(align(en, drafts, [MINE[0], "***", MINE[1], MINE[2]])) == [
        (0,), (1,), (2,), (3,)
    ]  # fmt: skip
    # the translation dropped the break: it is left without Arabic
    assert refs_of(align(en, drafts, [MINE[0], MINE[1], MINE[2]])) == [(0,), (), (1,), (2,)]


def test_without_drafts_lengths_only():
    rows = align(EN, [None] * len(EN), MINE)
    assert refs_of(rows) == [(0,), (1,), (2,), (3,), (4,)]
    assert all(r.similarity is None for r in rows)


def test_every_paragraph_used_once_even_when_very_uneven():
    mine = [f"فقرة {i}" for i in range(40)]
    rows = align(EN, DRAFT, mine)
    used = [j for r in rows for j in r.refs]
    assert used == list(range(40))
    assert align([], [], mine) == []


@pytest.fixture
def api(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = db.create_project(conn, "Novel").id
    with TestClient(create_app(Settings(db_path=path), transport=fake_ollama())) as client:
        yield client, pid, path


def test_parallel_chapter_alignment_and_approval(api):
    client, pid, path = api
    resp = client.post(
        f"/projects/{pid}/chapters/parallel",
        json={"english": "Chapter 1: Dawn\n\n" + "\n\n".join(EN), "arabic": "\n".join(MINE)},
    )
    assert resp.status_code == 201
    ch = resp.json()
    assert (ch["title"], ch["segment_count"], ch["paragraphs"]) == ("Chapter 1: Dawn", 6, 5)
    assert client.get(f"/chapters/{ch['id']}").json()["reference"] == "pending"

    with db.connect(path) as conn:  # the machine translation arrives
        drafts = ["الفصل الأول: الفجر", *DRAFT]  # the user's text has no heading
        for seg, text in zip(db.list_segments(conn, ch["id"]), drafts, strict=True):
            db.save_machine_text(conn, seg.id, text, model="m")
    body = client.get(f"/chapters/{ch['id']}/alignment").json()
    assert body["drafts"] == 6
    assert [r["parts"] for r in body["rows"]] == [[]] + [[m] for m in MINE]

    rows = [{"segment_id": r["segment_id"], "text": " ".join(r["parts"])} for r in body["rows"]]
    done = client.post(f"/chapters/{ch['id']}/alignment", json={"rows": rows}).json()
    assert done == {"approved": 5, "skipped": 1}
    detail = client.get(f"/chapters/{ch['id']}").json()
    assert detail["reference"] == "applied"
    assert [s["status"] for s in detail["segments"]] == ["machine_draft"] + ["approved"] * 5
    with db.connect(path) as conn:
        pairs = learning.edit_pairs(conn, project_id=pid)
    assert [(p.machine_text, p.final_text) for p in pairs] == list(zip(DRAFT, MINE, strict=True))
    assert body["rows"][0]["doubt"]  # the heading without Arabic is flagged


def test_alignment_errors(api, tmp_path):
    client, pid, _ = api
    assert client.get("/chapters/99/alignment").status_code == 404
    other = client.post(f"/projects/{pid}/chapters", json={"title": "T", "sections": ["Hi."]})
    assert client.get(f"/chapters/{other.json()['id']}/alignment").status_code == 404
    ch = client.post(
        f"/projects/{pid}/chapters/parallel", json={"english": "Hello.", "arabic": "مرحبًا."}
    ).json()
    bad = client.post(
        f"/chapters/{ch['id']}/alignment", json={"rows": [{"segment_id": 999, "text": "x"}]}
    )
    assert bad.status_code == 422
    assert (
        client.post(
            "/projects/999/chapters/parallel", json={"english": "a", "arabic": "ب"}
        ).status_code
        == 404
    )


def test_file_text(api, tmp_path):
    client, _, _ = api
    f = tmp_path / "mine.txt"
    f.write_text("سطر أول\nسطر ثان\n", encoding="utf-8")
    assert client.post("/files/text", json={"path": str(f)}).json()["text"].startswith("سطر أول")
    assert client.post("/files/text", json={"path": str(tmp_path / "x.png")}).status_code == 415
    assert client.post("/files/text", json={"path": str(tmp_path / "none.txt")}).status_code == 400
