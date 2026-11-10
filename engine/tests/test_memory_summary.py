import asyncio
import json

import httpx
import pytest
from conftest import FakeOllama

from engine import cli, db
from engine.memory import store
from engine.memory.context import load_memory
from engine.memory.summary import (
    MAX_WORDS,
    SummaryError,
    chunk,
    limit_words,
    summarize_chapter,
    summarize_paragraphs,
)
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter


def test_limit_words_cuts_at_sentence():
    text = ("كلمة " * 70).strip() + ". " + ("أخرى " * 70).strip() + "."
    out = limit_words(text, 120)
    assert out.endswith(".") and len(out.split()) == 70
    assert limit_words("قصير جدًا.", 120) == "قصير جدًا."


def test_limit_words_hard_cut_without_sentence_end():
    out = limit_words(" ".join(["كلمة"] * 200), 120)
    assert out.endswith("…") and len(out.split()) == 120


def test_chunk_respects_budget_and_order():
    paras = ["أ" * 300, "ب" * 300, "ج" * 300]  # ~100 tokens each
    assert chunk(paras, 250) == ["أ" * 300 + "\n\n" + "ب" * 300, "ج" * 300]
    assert chunk(paras, 10) == paras  # oversized paragraphs go alone


class SummaryModel:
    """Fake model answering summary/merge prompts; records every prompt."""

    def __init__(self):
        self.prompts: list[str] = []

    def install(self) -> httpx.MockTransport:
        def handler(request):
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "gemma3:12b"}]})
            prompt = json.loads(request.content)["messages"][-1]["content"]
            self.prompts.append(prompt)
            merge = prompt.startswith("هذه ملخّصات")
            text = "ملخص مدموج." if merge else "ملخص جزء. " + "زيادة " * 200
            line = {"message": {"content": text}, "done": True}
            return httpx.Response(
                200, content=(json.dumps(line, ensure_ascii=False) + "\n").encode()
            )

        return httpx.MockTransport(handler)


def test_long_chapter_is_chunked_then_merged():
    model = SummaryModel()
    client = OllamaClient(transport=model.install(), num_ctx=1800)  # chunks of ~600 tokens
    paras = ["فقرة طويلة " * 150] * 4  # ~550 tokens each
    out = asyncio.run(summarize_paragraphs(client, paras))
    assert out == "ملخص مدموج."
    assert len(model.prompts) == 5  # 4 chunk summaries + 1 merge
    assert all("120 كلمة" in p for p in model.prompts)
    merge = model.prompts[-1]
    assert "الجزء 1:" in merge and "الجزء 4:" in merge
    assert all(len(seg.split()) <= MAX_WORDS + 3 for seg in merge.split("الجزء")[1:])


def test_no_arabic_text_is_an_error():
    with pytest.raises(SummaryError):
        asyncio.run(summarize_paragraphs(OllamaClient(), []))


@pytest.fixture
def project(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    pid = db.create_project(conn, "P").id
    c1 = db.create_chapter(conn, pid, "C1", segment_chapter("One.\n\nTwo."))
    c2 = db.create_chapter(conn, pid, "C2", segment_chapter("Three."))
    yield conn, pid, c1.id, c2.id
    conn.close()


def test_summary_stored_from_final_or_machine_text_and_used_next_chapter(project):
    conn, pid, c1, _ = project
    a, b = db.list_segments(conn, c1)
    db.save_machine_text(conn, a.id, "واحد.")
    db.save_machine_text(conn, b.id, "اثنان آليًا.")
    db.save_final_text(conn, b.id, "اثنان بعد التحرير.")
    model = SummaryModel()
    client = OllamaClient(transport=model.install(), model="gemma3:12b")
    summary = asyncio.run(summarize_chapter(conn, client, c1))
    assert "واحد." in model.prompts[0] and "اثنان بعد التحرير." in model.prompts[0]
    assert "آليًا" not in model.prompts[0]
    assert summary.generated_by_model == "gemma3:12b"
    assert len(summary.summary_ar.split()) <= MAX_WORDS
    assert load_memory(conn, pid, c1).previous_summary == summary.summary_ar


def test_cli_summarize_and_auto_after_translate(project, monkeypatch, capsys):
    conn, _, c1, c2 = project
    model = SummaryModel()
    transport = model.install()
    real = cli.OllamaClient
    monkeypatch.setattr(cli, "OllamaClient", lambda **kw: real(transport=transport, **kw))
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]

    assert cli.main(["--db", dbp, "summarize", str(c1)]) == 1  # nothing translated yet
    assert "translate it first" in capsys.readouterr().err

    for s in db.list_segments(conn, c2):
        db.save_machine_text(conn, s.id, "ثلاثة.")
    assert cli.main(["--db", dbp, "summarize", str(c2)]) == 0
    assert "ملخص جزء." in capsys.readouterr().out
    assert cli.main(["--db", dbp, "summarize", str(c2), "--show"]) == 0
    assert store.get_summary(conn, c2) is not None

    # translate -> summary written automatically (unless --no-summary)
    assert cli.main(["--db", dbp, "translate", str(c1), "--quiet", "--no-extract"]) == 0
    assert store.get_summary(conn, c1) is not None
    assert "Summary saved" in capsys.readouterr().err


def test_empty_model_reply_is_not_saved(project, monkeypatch, capsys):
    conn, _, _, c2 = project
    for seg in db.list_segments(conn, c2):
        db.save_machine_text(conn, seg.id, "ثلاثة.")
    fake = FakeOllama(lambda paras: "")  # replies with nothing
    real = cli.OllamaClient
    monkeypatch.setattr(cli, "OllamaClient", lambda **kw: real(transport=fake.transport, **kw))
    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    assert cli.main(["--db", dbp, "summarize", str(c2)]) == 1
    assert "empty summary" in capsys.readouterr().err
    assert store.get_summary(conn, c2) is None
