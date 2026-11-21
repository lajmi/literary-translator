import pytest
from conftest import FakeOllama, marked_reply

from engine import cli, db
from engine.config import DEFAULT_MODEL
from engine.translator.segmenter import segment_chapter

CHAPTER = 'Chapter 1: Start\nOne.\n\n"Two," he said.\n\n***\n\nThree.\n\nFour.\n\nFive.'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    dbp = tmp_path / "c.db"
    conn = db.connect(dbp)
    p = db.create_project(conn, "P")
    ch = db.create_chapter(conn, p.id, "Chapter 1: Start", segment_chapter(CHAPTER))
    conn.close()

    fake = FakeOllama(marked_reply, models=(DEFAULT_MODEL, "qwen3:8b", "qwen3:4b"))
    real_client = cli.OllamaClient
    monkeypatch.setattr(
        cli, "OllamaClient", lambda **kw: real_client(transport=fake.transport, **kw)
    )
    return dbp, ch.id, fake


def _snapshot(dbp):
    conn = db.connect(dbp)
    rows = conn.execute("SELECT * FROM segments ORDER BY id").fetchall()
    conn.close()
    return [tuple(r) for r in rows]


def test_compare_writes_report_and_leaves_db_untouched(setup, tmp_path, capsys):
    dbp, chapter_id, fake = setup
    before = _snapshot(dbp)
    out = tmp_path / "reports" / "cmp.md"
    rc = cli.main(
        [
            "--db", str(dbp), "compare", str(chapter_id),
            "--models", "qwen3:8b", "qwen3:4b",
            "--batch-size", "12", "1",
            "--out", str(out),
        ]
    )  # fmt: skip
    assert rc == 0
    assert _snapshot(dbp) == before

    # 7 segments, "***" never sent -> 6 translatable.
    # batch 12: 1 request; batch 1: 6 requests; per model.
    assert [len(r) for r in fake.requests] == [6, 1, 1, 1, 1, 1, 1] * 2
    assert fake.models_used == ["qwen3:8b"] * 7 + ["qwen3:4b"] * 7

    report = out.read_text(encoding="utf-8")
    assert "\r\n" not in report
    assert "# Translation comparison: Chapter 1: Start" in report
    # default: examples on, as `translate` (none indexed here); nothing approved to score
    assert "| A | `qwen3:8b` | 12 | on (0 found) | — | 1 |" in report
    assert "| B | `qwen3:8b` | 1 | on (0 found) | — | 6 |" in report
    assert "| D | `qwen3:4b` | 1 | on (0 found) | — | 6 |" in report
    assert "### #0 · heading" in report
    assert "*Copied as-is (not sent to the model).*" in report
    assert '<p dir="rtl">AR(«Two,» he said.)</p>' in report  # quotes post-processed
    assert report.count("**A** · `qwen3:8b` · batch 12 · examples") == 6
    assert "Report written to" in capsys.readouterr().out


def test_compare_range_and_missing_model(setup, tmp_path):
    dbp, chapter_id, fake = setup
    out = tmp_path / "r.md"
    args = ["--db", str(dbp), "compare", str(chapter_id), "--start", "4", "--limit", "2"]
    assert cli.main([*args, "--out", str(out)]) == 0
    assert fake.requests == [["Three.", "Four."]]
    assert "### #4" in out.read_text(encoding="utf-8")
    assert "### #3" not in out.read_text(encoding="utf-8")

    assert cli.main([*args, "--models", "llama9:70b", "--out", str(out)]) == 1


def test_batch_size_must_be_positive(setup):
    dbp, chapter_id, _ = setup
    with pytest.raises(SystemExit):
        cli.main(["--db", str(dbp), "compare", str(chapter_id), "--batch-size", "0"])


def test_report_keeps_apostrophes_and_unescapes_model_entities(setup, tmp_path):
    """Report #78: model output with ' showed up as &#x27;."""
    dbp, chapter_id, fake = setup
    fake.reply = lambda paras: "\n\n".join(
        f"[[{n}]]\nتلك 'القوى' &#x27;السحرية&#x27; & <ب>" for n in range(1, len(paras) + 1)
    )
    out = tmp_path / "e.md"
    assert cli.main(["--db", str(dbp), "compare", str(chapter_id), "--out", str(out)]) == 0
    report = out.read_text(encoding="utf-8")
    assert "تلك 'القوى' 'السحرية' &amp; &lt;ب&gt;" in report
    assert "&#x27;" not in report
    assert "&quot;" not in report  # source "Two," he said. shown with real quotes
    assert '<blockquote>"Two," he said.</blockquote>' in report


def test_compare_num_ctx(setup, tmp_path):
    dbp, chapter_id, fake = setup
    out = tmp_path / "n.md"
    args = ["--db", str(dbp), "compare", str(chapter_id), "--limit", "2", "--out", str(out)]
    assert cli.main([*args, "--num-ctx", "4096"]) == 0
    assert set(fake.num_ctx_used) == {4096}
    assert "num_ctx 4096" in out.read_text(encoding="utf-8")
    assert fake.models_used[0] == "gemma3:12b"  # default model
