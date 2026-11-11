import asyncio
import json

import httpx
import pytest
from conftest import FakeOllama

from engine import cli, db
from engine.memory import store
from engine.memory.extract import (
    Candidate,
    ProposalError,
    extract_chapter,
    find_candidates,
    parse_proposals,
)
from engine.memory.store import Character, Term
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter

TEXTS = [
    "But on this particular day, Sunny decided to pamper himself.",
    '"Alright," said Sunless. The old policeman waited.',
    "No one knew what the Nightmare Spell was. Everyone feared the Nightmare Spell.",
    "His Aspects are useful, and every Aspect matters.",
    "Sunny looked at the Awakened. The Awakened ignored Sunny.",
    "Monday came. On Monday he slept.",  # stopword
    "He met Mr Smith once.",  # single non-initial occurrence, no tag
]


def test_find_candidates():
    names = {c.name: c for c in find_candidates(TEXTS, known=[])}
    assert names["Sunny"].count == 2  # not counted where it opens a paragraph
    assert names["Sunless"].in_dialogue_tag  # "said Sunless"
    assert names["Nightmare Spell"].count == 2
    assert names["Aspect"].count == 2 and "Aspects" not in names  # plural folded
    assert "Awakened" in names
    assert "Monday" not in names and "Smith" not in names and "Mr Smith" not in names
    assert "But" not in names and "No" not in names  # sentence starts
    assert names["Nightmare Spell"].example.startswith("No one knew")


def test_known_entries_excluded_case_insensitively():
    names = {c.name for c in find_candidates(TEXTS, known=["sunny", "Nightmare Spell"])}
    assert "Sunny" not in names and "Nightmare Spell" not in names and "Sunless" in names


CANDS = [Candidate("Sunny"), Candidate("Dream Realm"), Candidate("Nephis")]


def test_parse_valid_and_invalid_items():
    raw = json.dumps(
        {
            "items": [
                {"en": "Sunny", "type": "character", "ar": "صني", "gender": "male"},
                {"en": "dream realm", "type": "place", "ar": "عالم الأحلام", "gender": "male"},
                {"en": "Nephis", "type": "character", "ar": "Nephis"},  # Latin
                {"en": "Unknown", "type": "term", "ar": "مجهول"},  # not a candidate
                {"en": "Sunny", "type": "character", "ar": "سني"},  # duplicate
                {"en": "Nephis", "type": "monster", "ar": "نيفيس"},  # bad type
                {"en": "Nephis", "type": "character", "ar": "نيفيس/نفيس"},  # alternatives
                {"en": "Nephis", "type": "character", "ar": "نيفيس أو نفيس"},
                "garbage",
            ]
        },
        ensure_ascii=False,
    )
    proposals, invalid = parse_proposals(raw, CANDS)
    assert [(p.en, p.type, p.ar, p.gender) for p in proposals] == [
        ("Sunny", "character", "صني", "male"),
        ("Dream Realm", "place", "عالم الأحلام", "unknown"),  # gender only for characters
    ]
    assert invalid == 7


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", '{"items": "x"}', "{}"])
def test_parse_rejects_bad_shapes(raw):
    with pytest.raises(ProposalError):
        parse_proposals(raw, CANDS)


def test_parse_tolerates_code_fence():
    raw = '```json\n{"items": [{"en": "Sunny", "type": "character", "ar": "صني"}]}\n```'
    assert parse_proposals(raw, CANDS)[0][0].ar == "صني"


# --- end to end with a mocked model -----------------------------------------------


def _json_model(replies: list[str], seen: list[dict]):
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma3:12b"}]})
        seen.append(json.loads(request.content))
        line = {"message": {"content": replies[len(seen) - 1]}, "done": True}
        return httpx.Response(200, content=(json.dumps(line, ensure_ascii=False) + "\n").encode())

    return httpx.MockTransport(handler)


@pytest.fixture
def chapter(tmp_path):
    conn = db.connect(tmp_path / "x.db")
    pid = db.create_project(conn, "Shadow Slave").id
    other = db.create_project(conn, "Other").id
    store.add(conn, Character(pid, "Sunless", "صنلس", "male"))  # known: excluded
    store.add(conn, Term(pid, "Awakened", "المستيقظ", status="rejected"))  # rejected: excluded
    store.add(conn, Character(other, "Sunny", "سني", "female"))  # other project: irrelevant
    ch = db.create_chapter(
        conn, pid, "C1", segment_chapter("Chapter 1: Start\n" + "\n\n".join(TEXTS))
    )
    yield conn, pid, other, ch.id
    conn.close()


GOOD = json.dumps(
    {
        "items": [
            {"en": "Sunny", "type": "character", "ar": "صني", "gender": "male"},
            {"en": "Nightmare Spell", "type": "term", "ar": "تعويذة الكابوس"},
            {"en": "Aspect", "type": "term", "ar": "الجانب"},
        ]
    },
    ensure_ascii=False,
)


def test_extract_retries_bad_json_once_and_stores_suggestions(chapter):
    conn, pid, other, chapter_id = chapter
    seen: list[dict] = []
    client = OllamaClient(transport=_json_model(["{not json", GOOD], seen))
    result = asyncio.run(extract_chapter(conn, client, chapter_id))

    assert len(seen) == 2 and seen[0]["format"] == "json"
    prompt = seen[0]["messages"][0]["content"]
    assert "- Sunny:" in prompt and "Sunless" not in prompt and "Awakened" not in prompt
    assert "Start" not in prompt  # heading segment ignored
    assert result.error == "" and len(result.stored) == 3

    sunny = store.find_by_key(conn, "characters", pid, "Sunny")
    assert (sunny.name_ar, sunny.gender, sunny.status, sunny.first_chapter_id) == (
        "صني", "male", "suggested", chapter_id
    )  # fmt: skip
    assert store.find_by_key(conn, "glossary", pid, "Nightmare Spell").status == "suggested"
    # other project untouched
    assert store.find_by_key(conn, "characters", other, "Sunny").name_ar == "سني"
    assert store.find_by_key(conn, "glossary", other, "Nightmare Spell") is None


def test_extract_gives_up_after_second_bad_reply(chapter):
    conn, pid, _, chapter_id = chapter
    seen: list[dict] = []
    client = OllamaClient(transport=_json_model(["nope", "still nope"], seen))
    result = asyncio.run(extract_chapter(conn, client, chapter_id))
    assert len(seen) == 2 and result.stored == [] and "invalid JSON" in result.error
    assert store.list_entries(conn, "characters", pid, "suggested") == []


def test_suggestion_cli_flow(chapter, capsys, monkeypatch):
    conn, pid, _, chapter_id = chapter
    seen: list[dict] = []
    transport = _json_model([GOOD], seen)
    real = cli.OllamaClient
    monkeypatch.setattr(cli, "OllamaClient", lambda **kw: real(transport=transport, **kw))
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]

    assert cli.main(["--db", dbp, "extract", str(chapter_id)]) == 0
    assert "3 new suggestion(s)" in capsys.readouterr().err
    assert cli.main(["--db", dbp, "suggestions", str(pid)]) == 0
    out = capsys.readouterr().out
    sunny_id = next(line.split("\t")[0] for line in out.splitlines() if "Sunny" in line)
    spell_id = next(line.split("\t")[0] for line in out.splitlines() if "Nightmare Spell" in line)
    aspect_id = next(line.split("\t")[0] for line in out.splitlines() if "Aspect" in line)
    assert sunny_id.startswith("c") and spell_id.startswith("g")

    assert cli.main(["--db", dbp, "approve", sunny_id, "--ar", "سَني"]) == 0
    assert cli.main(["--db", dbp, "approve", spell_id]) == 0
    assert cli.main(["--db", dbp, "reject", aspect_id]) == 0
    assert cli.main(["--db", dbp, "approve", spell_id, "--gender", "male"]) == 1  # not a character
    assert cli.main(["--db", dbp, "approve", "c999"]) == 1
    with pytest.raises(SystemExit):
        cli.main(["--db", dbp, "approve", "x1"])

    sunny = store.find_by_key(conn, "characters", pid, "Sunny")
    assert (sunny.status, sunny.name_ar) == ("approved", "سَني")
    assert store.find_by_key(conn, "glossary", pid, "Aspect").status == "rejected"
    capsys.readouterr()
    assert cli.main(["--db", dbp, "suggestions", str(pid)]) == 0
    assert "No pending suggestions." in capsys.readouterr().out

    # rejected/approved entries are never proposed again
    seen.clear()
    assert cli.main(["--db", dbp, "extract", str(chapter_id)]) == 0
    prompt = seen[0]["messages"][0]["content"] if seen else ""
    assert "Aspect" not in prompt and "Sunny" not in prompt


def test_translate_runs_extraction_when_chapter_complete(tmp_path, monkeypatch, capsys):
    fake = FakeOllama()
    real = cli.OllamaClient
    monkeypatch.setattr(cli, "OllamaClient", lambda **kw: real(transport=fake.transport, **kw))
    dbp = str(tmp_path / "t.db")
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    db.create_chapter(conn, pid, "C", segment_chapter("\n\n".join(TEXTS)))
    conn.close()
    assert cli.main(["--db", dbp, "translate", "1", "--quiet", "--no-summary"]) == 0
    err = capsys.readouterr().err
    assert "Updating novel memory" in err
    assert "Suggestions skipped" in err  # the fake translator doesn't speak JSON
    assert len(fake.requests) == 1 + 2  # translation batch + JSON request and its retry


def test_plural_of_known_entry_is_not_suggested():
    """Found in real use: "Aspects" was suggested although "Aspect" was approved."""
    texts = ["His Aspects are useful. All Aspects matter.", "Two Witches came. The Witches left."]
    names = {c.name for c in find_candidates(texts, known=["Aspect", "Witch"])}
    assert "Aspects" not in names and "Witches" not in names
