import asyncio

import pytest
from conftest import FakeOllama

from engine import cli, db, pipeline
from engine.memory import store
from engine.memory.consistency import contains_form, missing_forms, normalize_ar
from engine.memory.context import Memory
from engine.memory.store import Alias, Character, Term
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter

# --- Arabic form matching ---------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "ابتسم صني.",
        "وصني ابتسم.",
        "قال لصني:",
        "فصني هنا",
        "كصني تمامًا",
        "صَنِي ابتسم",  # diacritics
        "صنيٌّ",  # tanween/shadda + suffix-free
    ],
)
def test_name_with_prefixes(text):
    assert contains_form(text, "صني")


@pytest.mark.parametrize(
    "text",
    [
        "عن تعويذة الكابوس.",
        "وتعويذة الكابوس",
        "بتعويذة الكابوس",
    ],
)
def test_multiword_term(text):
    assert contains_form(text, "تعويذة الكابوس")


@pytest.mark.parametrize(
    "text",
    ["الكابوس", "والكابوس", "بالكابوس", "للكابوس", "فللكابوس", "كالكابوس", "الكابوسُ"],
)
def test_definite_article_forms(text):
    assert contains_form(text, "الكابوس")


@pytest.mark.parametrize(
    ("text", "form"),
    [
        # real cases from the gemma3:12b run (grammar, same word choice)
        ("وأن تصبح مستيقظًا", "المستيقظ"),  # indefinite + tanween alef
        ("أقرب مُستيقِظٍ", "المستيقظ"),
        ("ستُنقَل إلى كابوسك الأول", "الكابوس الأول"),  # possessive in a construct
        ("التحقق من سماتك", "السمة"),  # feminine plural + pronoun
        ("قوة تعويذته", "التعويذة"),  # ة -> ت before a pronoun
        ("تعويذة كابوس", "تعويذة الكابوس"),  # indefinite construct
        ("مستيقظة", "المستيقظ"),  # feminine
        ("المستيقظون", "مستيقظ"),  # article + plural suffix on an indefinite form
        ("بالمستيقظين", "المستيقظ"),
        ("أخته", "أخت"),  # pronoun suffix
        ("إلى الشرطيّ العجوز", "الشرطي العجوز"),
    ],
)
def test_suffixes_and_article(text, form):
    assert contains_form(text, form)


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("سني", "صني"),  # different spelling
        ("سَني", "ساني"),  # real case: two spellings of Sunny in one chapter
        ("صنيع", "صني"),  # longer word, not an allowed ending
        ("الشرطي القديم", "الشرطي العجوز"),  # real case: "former" instead of "old"
        ("شرطي المرور العجوز", "الشرطي العجوز"),  # real case: extra word in between
        ("سحر الكابوس", "تعويذة الكابوس"),  # real case: other word for "Spell"
        ("وجهتك", "الجانب"),  # real case: "direction" for Aspect
    ],
)
def test_wrong_forms_are_missing(text, form):
    assert not contains_form(text, form)


def test_normalize_alef_and_yaa():
    assert normalize_ar("\u0625\u0623\u0622\u0671\u0649") == "\u0627" * 4 + "\u064a"
    assert contains_form("مشى", "مشي") and contains_form("أحمد", "احمد")


MEM = Memory(
    characters=(
        Character(
            1, "Sunny", "صني", "male", aliases=(Alias("the old policeman", "الشرطي العجوز"),)
        ),
    ),
    terms=(Term(1, "Nightmare Spell", "تعويذة الكابوس"),),
)


def test_missing_forms_per_segment():
    src = "The old policeman told Sunny about the Nightmare Spell."
    assert missing_forms(MEM, src, "أخبر الشرطي العجوز صني عن تعويذة الكابوس.") == []
    assert missing_forms(MEM, src, "أخبر الشرطي المسن سني عن التعويذة.") == [
        ("Sunny", "صني"),
        ("the old policeman", "الشرطي العجوز"),
        ("Nightmare Spell", "تعويذة الكابوس"),
    ]
    assert missing_forms(MEM, "Nobody here.", "لا أحد") == []


# --- pipeline: retry and warnings -------------------------------------------------


@pytest.fixture
def chapter(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    pid = db.create_project(conn, "Shadow Slave").id
    store.add(conn, Character(pid, "Sunny", "صني", "male"))
    store.add(conn, Term(pid, "Nightmare Spell", "تعويذة الكابوس"))
    text = "Sunny yawned.\n\nThe Nightmare Spell came.\n\nThe room was cold."
    ch = db.create_chapter(conn, pid, "C1", segment_chapter(text))
    yield conn, ch.id
    conn.close()


def _run(conn, chapter_id, fake, **kw):
    client = OllamaClient(transport=fake.transport)

    async def go():
        return [ev async for ev in pipeline.translate_chapter(conn, client, chapter_id, **kw)]

    return asyncio.run(go())


TRANSLATIONS = {
    "Sunny yawned.": ("تثاءب سني.", "تثاءب صني."),  # (first try, after reminder)
    "The Nightmare Spell came.": ("جاءت لعنة الكابوس.", "جاءت لعنة الكابوس."),  # stays wrong
    "The room was cold.": ("كانت الغرفة باردة.", "كانت الغرفة باردة."),
}


def _model(fake_ref):
    def reply(paras):
        retry = bool(fake_ref[0].reminders[-1])
        return "\n\n".join(
            f"[[{n}]]\n{TRANSLATIONS[p][retry]}" for n, p in enumerate(paras, start=1)
        )

    return reply


def test_retry_fixes_one_and_flags_the_other(chapter):
    conn, chapter_id = chapter
    ref = [None]
    fake = FakeOllama(_model(ref))
    ref[0] = fake
    events = _run(conn, chapter_id, fake)

    # memory block injected into the batch request
    assert "Sunny ← صني — ذكر. ✗ نظرت صني" in fake.system_prompts[0]
    assert "Nightmare Spell ← تعويذة الكابوس" in fake.system_prompts[0]
    # one batch + two single-segment retries, each with a reminder for its own term
    assert [r for r in fake.requests] == [
        ["Sunny yawned.", "The Nightmare Spell came.", "The room was cold."],
        ["Sunny yawned."],
        ["The Nightmare Spell came."],
    ]
    assert "Sunny ← صني" in fake.reminders[1] and "Nightmare" not in fake.reminders[1]
    assert "Nightmare Spell ← تعويذة الكابوس" in fake.reminders[2]

    segs = db.list_segments(conn, chapter_id)
    assert [(s.machine_text, s.glossary_warning) for s in segs] == [
        ("تثاءب صني.", None),
        ("جاءت لعنة الكابوس.", ["Nightmare Spell"]),
        ("كانت الغرفة باردة.", None),
    ]
    done = events[-1]
    assert (done.event, done.glossary_warnings, done.retries) == ("done", 1, 2)
    seg_events = {e.position: e.warnings for e in events if e.event == "segment"}
    assert seg_events == {0: [], 1: ["Nightmare Spell"], 2: []}


def test_no_memory_no_check(chapter):
    conn, chapter_id = chapter
    ref = [None]
    fake = FakeOllama(_model(ref))
    ref[0] = fake
    events = _run(conn, chapter_id, fake, use_memory=False)
    assert len(fake.requests) == 1 and "ذاكرة الرواية" not in fake.system_prompts[0]
    assert events[-1].glossary_warnings == 0


def test_show_reports_warnings(chapter, tmp_path, capsys, monkeypatch):
    conn, chapter_id = chapter
    ref = [None]
    fake = FakeOllama(_model(ref))
    ref[0] = fake
    _run(conn, chapter_id, fake)
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    assert cli.main(["--db", dbp, "show", str(chapter_id), "--width", "120"]) == 0
    out = capsys.readouterr().out
    assert "1 segment(s) with glossary warnings" in out
    assert "⚠ missing: Nightmare Spell" in out


def test_compare_uses_memory_and_reports_warnings(chapter, tmp_path, monkeypatch):
    conn, chapter_id = chapter
    ref = [None]
    fake = FakeOllama(_model(ref))
    ref[0] = fake
    real = cli.OllamaClient
    monkeypatch.setattr(cli, "OllamaClient", lambda **kw: real(transport=fake.transport, **kw))
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    before = conn.execute("SELECT * FROM segments").fetchall()
    out = tmp_path / "r.md"
    assert cli.main(["--db", dbp, "compare", str(chapter_id), "--out", str(out)]) == 0
    report = out.read_text(encoding="utf-8")
    assert "- Novel memory: 1 characters, 1 terms" in report
    assert "| A | `gemma3:12b` | 12 | on (0 found) | — | 3 | 0 | 0 | 1 | 0 | 0 | 2 |" in report
    assert "⚠ missing: Nightmare Spell" in report
    assert [tuple(r) for r in conn.execute("SELECT * FROM segments")] == [tuple(r) for r in before]


def test_api_returns_glossary_warning(chapter, tmp_path):
    from fastapi.testclient import TestClient

    from engine.api import create_app
    from engine.config import Settings

    conn, chapter_id = chapter
    ref = [None]
    fake = FakeOllama(_model(ref))
    ref[0] = fake
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    app = create_app(Settings(db_path=dbp), transport=fake.transport)
    with TestClient(app) as c:
        events = c.post(f"/chapters/{chapter_id}/translate").text.splitlines()
        done = next(e for e in events if '"event": "done"' in e)
        assert '"glossary_warnings": 1' in done
        assert '"event": "memory"' in events[-1]
        segs = c.get(f"/chapters/{chapter_id}").json()["segments"]
    assert [s["glossary_warning"] for s in segs] == [None, ["Nightmare Spell"], None]


def test_construct_state_is_not_a_false_miss():
    """«تعويذة الكابوس» must satisfy "Nightmare Spell" without also demanding «التعويذة»."""
    mem = Memory(terms=(Term(1, "Spell", "التعويذة"), Term(1, "Nightmare Spell", "تعويذة الكابوس")))
    assert missing_forms(mem, "He knew the Nightmare Spell.", "عرف تعويذة الكابوس.") == []
    assert missing_forms(mem, "The Spell chose him.", "اختارته اللعنة.") == [("Spell", "التعويذة")]


def test_glossary_aliases_are_accepted_forms():
    nightmare = Term(1, "Nightmare", "كابوس", aliases=("كوابيس",))
    awakened = Term(1, "Awakened", "المستيقظ", aliases=("المستيقظون",))
    mem = Memory(terms=(nightmare, awakened))
    src = "Nightmares are trials. The Awakened came."
    assert missing_forms(mem, src, "الكوابيس اختبارات. جاء المستيقظون.") == []
    assert missing_forms(mem, src, "الأحلام السيئة اختبارات. جاء المستيقظون.") == [
        ("Nightmare", "كابوس")  # warning names the approved form
    ]
