import asyncio

import pytest
from conftest import FakeOllama

from engine import cli, db, pipeline
from engine.memory import store
from engine.memory.context import Memory
from engine.memory.gender import gender_issues, strip_dialogue
from engine.memory.store import Alias, Character
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter

SUNNY = Character(1, "Sunny", "ساني", "male", aliases=(Alias("Sunless", "سانلس"),))
RAIN = Character(1, "Rain", "رين", "female")
MEM = Memory(characters=(SUNNY, RAIN))


def issues(source, translation, kind="narration"):
    return [en for en, _, _ in gender_issues(MEM, source, kind, translation)]


@pytest.mark.parametrize(
    "translation",
    [
        # real mistakes of gemma3:12b in chapter 1
        "نظرت ساني حَوْلَه بفضول.",  # #13
        "بعد بضع دقائق، كانت ساني تتنهد.",  # #38
        "أعطته ساني نظرة متسائلة.",  # #62 (verb + object pronoun)
        "كانت ساني تغرق في النعاس.",  # #77
        "فبدأت ساني تفكر.",  # prefix ف
        "أصبحت سانلس هادئة.",  # alias
    ],
)
def test_feminine_form_before_male_name(translation):
    assert issues("Sunny looked around.", translation) == ["Sunny"]


@pytest.mark.parametrize(
    "translation",
    [
        "نظر ساني حوله بفضول.",
        "كان ساني يغرق في النعاس.",
        "التفت ساني إلى الباب.",  # masculine verb whose root ends in ت
        "سمع صوت ساني.",  # noun ending in ت
        "كلمات ساني كانت قليلة.",  # feminine plural noun
        "كانت جفون ساني ثقيلة.",  # كانت agrees with "eyelids", not with Sunny
        "قال: «نظرتُ ساني إلى الأمر»",  # inside dialogue
    ],
)
def test_correct_or_unrelated_forms_pass(translation):
    assert issues("Sunny looked around.", translation) == []


def test_female_character_with_masculine_form():
    assert issues("Rain smiled.", "ابتسم رين بخجل.") == ["Rain"]
    assert issues("Rain smiled.", "كان رين صغيرًا.") == ["Rain"]
    assert issues("Rain smiled.", "ابتسمت رين بخجل.") == []


def test_only_narration_and_only_characters_in_source():
    assert issues("Sunny looked around.", "نظرت ساني.", kind="dialogue") == []
    assert issues("The room was cold.", "نظرت ساني.") == []  # Sunny not in this source
    unknown = Memory(characters=(Character(1, "Kai", "كاي"),))
    assert gender_issues(unknown, "Kai waved.", "narration", "لوّحت كاي.") == []


def test_strip_dialogue_handles_unclosed_quote():
    assert "نظرت" not in strip_dialogue("قال: «نظرت ساني")


# --- pipeline: retry and warning ----------------------------------------------------


@pytest.fixture
def chapter(tmp_path):
    conn = db.connect(tmp_path / "g.db")
    pid = db.create_project(conn, "P").id
    store.add(conn, SUNNY.__class__(**{**SUNNY.__dict__, "project_id": pid}))
    ch = db.create_chapter(conn, pid, "C", segment_chapter("Sunny looked around.\n\nSunny yawned."))
    yield conn, ch.id
    conn.close()


def _run(conn, chapter_id, fake):
    client = OllamaClient(transport=fake.transport)

    async def go():
        return [ev async for ev in pipeline.translate_chapter(conn, client, chapter_id)]

    return asyncio.run(go())


def test_gender_retry_fixes_one_and_flags_other(chapter):
    conn, chapter_id = chapter
    answers = {
        "Sunny looked around.": ("نظرت ساني حوله.", "نظر ساني حوله."),  # fixed by the retry
        "Sunny yawned.": ("تثاءبت ساني.", "تثاءبت ساني بعمق."),  # still wrong
    }
    ref = []

    def reply(paras):
        retry = bool(ref[0].reminders[-1])
        return "\n\n".join(f"[[{n}]]\n{answers[p][retry]}" for n, p in enumerate(paras, 1))

    fake = FakeOllama(reply)
    ref.append(fake)
    events = _run(conn, chapter_id, fake)
    assert "ساني ذكر: ✗ نظرت ساني" in fake.reminders[1]
    segs = db.list_segments(conn, chapter_id)
    assert [(s.machine_text, s.gender_warning) for s in segs] == [
        ("نظر ساني حوله.", None),
        ("تثاءبت ساني.", ["Sunny"]),  # tie: the first translation is kept
    ]
    done = next(e for e in events if e.event == "done")
    assert (done.gender_detected, done.gender_warnings, done.retries) == (2, 1, 2)

    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    assert cli.main(["--db", dbp, "show", str(chapter_id), "--width", "100"]) == 0
