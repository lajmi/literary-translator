import asyncio
import base64
import json
from itertools import pairwise

import httpx
import pytest
from test_png import make_png, random_rows

from engine.fileio.png import PngInfo, decode_rows, png_info
from engine.ocr import (
    VISION_PROMPT,
    clean_transcription,
    merge_tile_texts,
    plan_tiles,
    transcribe_png,
)
from engine.translator.ollama_client import OllamaClient

# --- tiling plan ----------------------------------------------------------------


def test_not_tall_is_one_tile():
    assert plan_tiles(1250, 746) == [(0, 746)]
    assert plan_tiles(1000, 2000) == [(0, 2000)]  # exactly 2:1 is still sent whole


def test_tall_screenshot_plan():
    tiles = plan_tiles(1250, 5000)  # tiles <= 937 rows (0.75 x width), 94-row overlap
    assert len(tiles) == 6
    assert tiles[0] == (0, 912) and tiles[-1][1] == 5000
    assert {b - t for t, b in tiles[:-1]} == {912}
    assert all(b1 - t2 == 94 for (_, b1), (t2, _) in pairwise(tiles))


@pytest.mark.parametrize("width", [10, 40, 720, 1250])
@pytest.mark.parametrize("ratio", [2.01, 2.5, 3.3, 7.9, 40])
def test_tiles_cover_evenly_with_min_overlap(width, ratio):
    height = int(width * ratio) + 1
    tiles = plan_tiles(width, height)
    max_h = int(width * 0.75)
    shared = round(max_h * 0.10)
    assert tiles[0][0] == 0 and tiles[-1][1] == height
    assert all(b - t <= max_h for t, b in tiles)
    assert all(b1 - t2 >= shared for (_, b1), (t2, _) in pairwise(tiles))
    assert all(t2 > t1 for (t1, _), (t2, _) in pairwise(tiles))
    # fewest tiles: one less could not cover the height
    n = len(tiles)
    assert (n - 1) * max_h - (n - 2) * shared < height


def test_bad_overlap():
    with pytest.raises(ValueError):
        plan_tiles(10, 100, overlap=0.5)


# --- merging ----------------------------------------------------------------------

PAGE = [
    "Chapter 1: Nightmare Begins",
    "",
    "A frail-looking young man with pale skin and dark circles under his eyes",
    "was sitting on a rusty bench across from the police station.",
    "",
    "After all, his life was coming to an end.",
    "",
    '"Ah! So bitter!"',
    "",
    "Giving the cup of coffee an intense look, Sunny sighed and forced himself",
    "to drink some more. Bitter or not, he was determined to get his money's worth.",
    "",
    '"Tsk. What a rip-off."',
]


def test_merge_exact_overlap():
    a = "\n".join(PAGE[:9])
    b = "\n".join(PAGE[5:])
    assert merge_tile_texts([a, b]) == "\n".join(PAGE)


def test_merge_with_lines_cut_at_tile_edges():
    # Tile A ends with the top half of a line (OCR'd as a fragment);
    # tile B starts with the bottom half of a line A has in full.
    a = "\n".join([*PAGE[:10], "to drink some more. Bitter or n"])
    b = "\n".join(["sitting on a rusty bench acr", *PAGE[3:]])
    assert merge_tile_texts([a, b]) == "\n".join(PAGE)


def test_merge_tolerates_ocr_differences_and_keeps_longer_copy():
    a = "\n".join([*PAGE[:8], "Giving the cup of coffee an intense look, Sunny sighed and forced"])
    b = "\n".join(
        [
            "“Ah! So bitter!”",  # curly quotes this time
            "",
            "Giving the cup of coffee an intense look, Sunny sighed and forced himself",
            *PAGE[10:],
        ]
    )
    out = merge_tile_texts([a, b]).splitlines()
    assert (
        out.count("Giving the cup of coffee an intense look, Sunny sighed and forced himself") == 1
    )
    assert not any(line.endswith("and forced") for line in out)
    assert len([x for x in out if "So bitter" in x]) == 1
    assert out[-1] == '"Tsk. What a rip-off."'


def test_merge_three_tiles_and_empty_tile():
    t1 = "\n".join(PAGE[:6])
    t2 = "\n".join(PAGE[3:10])
    t3 = "\n".join(PAGE[8:])
    assert merge_tile_texts([t1, "", t2, t3]) == "\n".join(PAGE)


def test_merge_tolerates_a_misread_line_inside_the_overlap():
    a = "\n".join(PAGE[:10])
    b_lines = PAGE[5:]
    b_lines[2] = '"Ah! Sa b1tter!!"'  # garbled differently in tile B
    b_lines[4] = "Giving the cup of coffee an intense look, Sunny sighed and forced himself"
    out = merge_tile_texts([a, "\n".join(b_lines)])
    assert out == "\n".join(PAGE)


def test_merge_when_tiles_disagree_about_blank_lines():
    """Real gemma3 output: one tile put a blank line after every line, the next none."""
    text_lines = [line for line in PAGE if line]
    a = "\n\n".join(text_lines[:6])  # blank line between every line
    b = "\n".join(text_lines[4:])  # no blank lines at all
    out = [line for line in merge_tile_texts([a, b]).splitlines() if line]
    assert out == text_lines


def test_similar_but_different_lines_are_not_a_false_overlap():
    """Lines that resemble each other must not align beyond the physical overlap."""
    lines = [f"Line {n:03d}. The old policeman waited for a second then nodded." for n in range(60)]
    a = "\n".join(lines[:32])
    b = "\n".join(lines[29:])  # true overlap: 3 lines (~10% of a tile)
    assert merge_tile_texts([a, b], shared_fraction=0.1).splitlines() == lines


def test_no_overlap_found_concatenates():
    assert merge_tile_texts(["First tile line one.", "Completely different text."]) == (
        "First tile line one.\nCompletely different text."
    )


def test_short_lines_alone_do_not_count_as_overlap():
    # A repeated short line ("Oh.") must not be taken as a tile overlap.
    assert merge_tile_texts(['He said:\n"Oh."', '"Oh."\nShe left.']) == (
        'He said:\n"Oh."\n"Oh."\nShe left.'
    )


def test_clean_transcription():
    raw = "```text\n**Chapter 1: Nightmare Begins**\n\nA line.  \n```"
    assert clean_transcription(raw) == "Chapter 1: Nightmare Begins\n\nA line."


# --- end to end with a mocked vision model ---------------------------------------


def _vision_transport(seen: list[dict], replies: list[str]) -> httpx.MockTransport:
    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        text = replies[len(seen) - 1]
        lines = [{"message": {"content": text}, "done": True, "eval_count": 5,
                  "eval_duration": 10**9}]  # fmt: skip
        return httpx.Response(200, content="".join(json.dumps(x) + "\n" for x in lines).encode())

    return httpx.MockTransport(handler)


def test_small_image_sent_once_unchanged():
    info = PngInfo(20, 30, 8, 2, 0)
    data = make_png(info, random_rows(info), [4] * 30)
    seen: list[dict] = []
    client = OllamaClient(transport=_vision_transport(seen, ["Hello."]))
    assert asyncio.run(transcribe_png(client, data)) == "Hello."
    (msg,) = seen[0]["messages"]
    assert msg["content"] == VISION_PROMPT
    assert base64.b64decode(msg["images"][0]) == data  # original bytes, not re-encoded


def test_tall_image_tiled_and_merged():
    info = PngInfo(40, 84, 8, 6, 0)  # > 2:1 -> 3 tiles of 30 rows, 3-row overlap
    rows = random_rows(info)
    data = make_png(info, rows, [i % 5 for i in range(84)])
    replies = ["\n".join(PAGE[:6]), "\n".join(PAGE[3:10]), "\n".join(PAGE[8:])]
    seen: list[dict] = []
    tiles = []
    client = OllamaClient(transport=_vision_transport(seen, replies))
    text = asyncio.run(transcribe_png(client, data, on_tile=tiles.append))

    assert text == "\n".join(PAGE)
    assert plan_tiles(40, 84) == [(0, 30), (27, 57), (54, 84)]
    assert [(t.top, t.bottom) for t in tiles] == plan_tiles(40, 84)
    assert [t.count for t in tiles] == [3, 3, 3]
    for body, (top, bottom) in zip(seen, plan_tiles(40, 84), strict=True):
        tile = base64.b64decode(body["messages"][0]["images"][0])
        assert png_info(tile).height == bottom - top
        assert decode_rows(tile)[1] == rows[top:bottom]


# --- import integration (CLI + API) ----------------------------------------------


class FakeVision:
    """Mock Ollama for OCR: /api/tags plus one reply per image request."""

    def __init__(self, replies: list[str], models=("gemma3:12b", "gemma3:4b")):
        self.replies = replies
        self.models = models
        self.bodies: list[dict] = []

    def handler(self, request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})
        body = json.loads(request.content)
        self.bodies.append(body)
        text = self.replies[len(self.bodies) - 1]
        line = {"message": {"content": text}, "done": True, "eval_count": 5, "eval_duration": 10**9}
        return httpx.Response(200, content=(json.dumps(line) + "\n").encode())

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)


@pytest.fixture
def tall_png(tmp_path):
    info = PngInfo(40, 84, 8, 2, 0)  # 3 tiles with the default plan
    path = tmp_path / "Chapter1.png"
    path.write_bytes(make_png(info, random_rows(info), [2] * 84))
    return path


def _patch_vision(monkeypatch, fake):
    from engine import ocr

    real = ocr.OllamaClient
    monkeypatch.setattr(
        ocr, "OllamaClient", lambda **kw: real(**{**kw, "transport": fake.transport})
    )


def test_cli_imports_tall_png(tmp_path, tall_png, monkeypatch, capsys):
    from engine import cli, db

    fake = FakeVision(["\n".join(PAGE[:6]), "\n".join(PAGE[3:10]), "\n".join(PAGE[8:])])
    _patch_vision(monkeypatch, fake)
    dbp = str(tmp_path / "o.db")
    cli.main(["--db", dbp, "new-project", "P"])
    assert cli.main(["--db", dbp, "import", "1", str(tall_png), "--vision-model", "gemma3:4b"]) == 0

    captured = capsys.readouterr()
    assert "OCR tile 3/3" in captured.err
    assert "'Chapter 1: Nightmare Begins'" in captured.out
    assert [b["model"] for b in fake.bodies] == ["gemma3:4b"] * 3
    assert {b["options"]["temperature"] for b in fake.bodies} == {0.0}
    assert {b["options"]["num_predict"] for b in fake.bodies} == {4096}
    conn = db.connect(dbp)
    segs = db.list_segments(conn, 1)
    conn.close()
    assert segs[0].kind == "heading"
    assert segs[1].source_text.startswith("A frail-looking young man")
    assert segs[1].source_text.endswith("across from the police station.")  # lines unwrapped
    assert [s.source_text for s in segs].count("After all, his life was coming to an end.") == 1
    assert segs[-1].source_text == '"Tsk. What a rip-off."'


def test_api_imports_png_with_vision_model_setting(tmp_path, tall_png):
    from fastapi.testclient import TestClient

    from engine.api import create_app
    from engine.config import Settings

    fake = FakeVision(["\n".join(PAGE[:6]), "\n".join(PAGE[3:10]), "\n".join(PAGE[8:])])
    app = create_app(
        Settings(db_path=tmp_path / "a.db", vision_model="gemma3:4b"), transport=fake.transport
    )
    with TestClient(app) as c:
        pid = c.post("/projects", json={"title": "P"}).json()["id"]
        r = c.post("/chapters/import", json={"project_id": pid, "path": str(tall_png)})
        assert r.status_code == 201, r.text
        assert r.json()["title"] == "Chapter 1: Nightmare Begins"
    assert [b["model"] for b in fake.bodies] == ["gemma3:4b"] * 3


def test_missing_vision_model_and_jpeg(tmp_path, tall_png, monkeypatch, capsys):
    from engine import cli

    _patch_vision(monkeypatch, FakeVision([], models=("qwen3:8b",)))
    dbp = str(tmp_path / "o.db")
    cli.main(["--db", dbp, "new-project", "P"])
    assert cli.main(["--db", dbp, "import", "1", str(tall_png)]) == 1
    assert "ollama pull gemma3:12b" in capsys.readouterr().err

    jpg = tmp_path / "page.jpg"
    jpg.write_bytes(b"\xff\xd8\xff\xe0")
    assert cli.main(["--db", dbp, "import", "1", str(jpg)]) == 1
    assert "convert page.jpg to PNG" in capsys.readouterr().err

    fake_png = tmp_path / "broken.png"
    fake_png.write_bytes(b"not a png")  # rejected before Ollama is contacted
    assert cli.main(["--db", dbp, "import", "1", str(fake_png)]) == 1
    assert "not a PNG" in capsys.readouterr().err


def test_vision_model_setting_precedence(tmp_path, monkeypatch):
    from engine.config import Settings

    f = tmp_path / "s.json"
    f.write_text(json.dumps({"vision_model": "gemma3:4b"}), encoding="utf-8")
    assert Settings.load(f).vision_model == "gemma3:4b"
    monkeypatch.setenv("LT_VISION_MODEL", "llava:7b")
    assert Settings.load(f).vision_model == "llava:7b"
    assert Settings().vision_model == "gemma3:12b"
