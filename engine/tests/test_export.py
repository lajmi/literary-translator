"""Phase 6: export to TXT, DOCX (RTL) and EPUB 3 (valid, RTL, Amiri embedded)."""

import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import docx
import pytest
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from engine import cli, db
from engine.api import create_app
from engine.config import Settings
from engine.export import MARK, MISSING, ExportError, collect, export
from engine.export.epub import FONT_FILES
from engine.export.txt import render_txt
from engine.export.word import _PPR, _RPR, build_docx
from engine.translator.segmenter import segment_chapter

CHAPTER_1 = (
    "Chapter 1: Nightmare Begins\n\n"
    "Sunny woke up.\n\n"
    "“Hello,” he said.\n\n"
    "***\n\n"
    "The machine wrote this.\n\n"
    "Nobody translated this."
)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def make_novel(conn):
    """Chapter 1: heading, approved, edited dialogue, scene break, machine draft,
    untranslated. Chapter 2 (deleted) and chapter 3 (approved)."""
    p = db.create_project(conn, "ظل العبد", original_title="Shadow Slave", author="Guiltythree")
    ch1 = db.create_chapter(conn, p.id, "Chapter 1: Nightmare Begins", segment_chapter(CHAPTER_1))
    head, woke, hello, brk, draft, _pending = db.list_segments(conn, ch1.id)
    db.save_machine_text(conn, head.id, "الفصل الأول: بداية الكابوس", model="m")
    db.set_status(conn, head.id, "approved")
    db.save_machine_text(conn, woke.id, "استيقظ صني.", model="m")
    db.set_status(conn, woke.id, "approved")
    db.save_machine_text(conn, hello.id, '"مرحبا" قال.', model="m")
    db.save_final_text(conn, hello.id, "«مرحبًا»، قال.\nثم صمت.", "edited")
    db.save_machine_text(conn, brk.id, "***", model="m")
    db.save_machine_text(conn, draft.id, "كتبت الآلة هذا.", model="m")
    gone = db.create_chapter(conn, p.id, "Deleted", segment_chapter("Gone."))
    db.delete_chapter(conn, gone.id)
    ch3 = db.create_chapter(conn, p.id, "Chapter 2", segment_chapter("It rained."))
    (rain,) = db.list_segments(conn, ch3.id)
    db.save_machine_text(conn, rain.id, "أمطرت.", model="m")
    db.set_status(conn, rain.id, "approved")
    return p.id


# --- collecting the book ---------------------------------------------------------------


def test_collect_titles_scene_breaks_dialogue_and_marks(conn):
    pid = make_novel(conn)
    book = collect(conn, pid)
    assert [c.title for c in book.chapters] == ["الفصل الأول: بداية الكابوس", "Chapter 2"]
    assert [c.number for c in book.chapters] == [1, 2]  # the deleted chapter doesn't count
    blocks = book.chapters[0].blocks
    assert [(b.kind, b.text, b.unreviewed) for b in blocks] == [
        ("paragraph", "استيقظ صني.", False),
        ("paragraph", "«مرحبًا»، قال.\nثم صمت.", False),  # edited = reviewed; « » kept
        ("scene_break", "***", False),
        ("paragraph", "كتبت الآلة هذا.", True),
        ("missing", MISSING, True),
    ]
    assert blocks[1].dialogue


@pytest.mark.parametrize(
    ("mode", "texts", "counts"),
    [
        ("mark", ["استيقظ صني.", "كتبت الآلة هذا.", MISSING], (3, 1, 0, 1)),
        ("plain", ["استيقظ صني.", "كتبت الآلة هذا."], (3, 1, 0, 1)),
        ("omit", ["استيقظ صني."], (2, 0, 1, 1)),
    ],
)
def test_unreviewed_modes(conn, mode, texts, counts):
    pid = make_novel(conn)
    from engine.export import Report

    report = Report()
    book = collect(conn, pid, 1, 1, mode, report)
    paragraphs = [b.text for b in book.chapters[0].blocks if b.kind in ("paragraph", "missing")]
    assert [t for t in paragraphs if not t.startswith("«")] == texts
    assert (report.paragraphs, report.unreviewed, report.omitted, report.untranslated) == counts
    if mode != "mark":
        assert not any(b.unreviewed for b in book.chapters[0].blocks)


def test_heading_of_an_omitted_unreviewed_chapter_falls_back_to_the_title(conn):
    p = db.create_project(conn, "P")
    ch = db.create_chapter(conn, p.id, "Prologue", segment_chapter("Prologue\n\nText."))
    head, text = db.list_segments(conn, ch.id)
    db.save_machine_text(conn, head.id, "تمهيد", model="m")
    db.save_machine_text(conn, text.id, "نص.", model="m")
    assert collect(conn, p.id, unreviewed="plain").chapters[0].title == "تمهيد"
    assert collect(conn, p.id, unreviewed="omit").chapters[0].title == "Prologue"


def test_chapter_range_and_errors(conn):
    pid = make_novel(conn)
    assert [c.number for c in collect(conn, pid, 2, 2).chapters] == [2]
    for first, last in ((0, 1), (2, 1), (1, 3)):
        with pytest.raises(ExportError, match="range"):
            collect(conn, pid, first, last)
    with pytest.raises(ExportError, match="not found"):
        collect(conn, 99)
    with pytest.raises(ExportError, match="unreviewed"):
        collect(conn, pid, unreviewed="hide")


# --- TXT ---------------------------------------------------------------------------------


def test_txt(conn, tmp_path):
    pid = make_novel(conn)
    report = export(conn, pid, "txt", tmp_path / "book.txt")
    text = (tmp_path / "book.txt").read_bytes().decode("utf-8")
    assert "\r" not in text
    assert text == render_txt(collect(conn, pid))
    assert text.startswith("ظل العبد\nShadow Slave — Guiltythree\n\n\nالفصل الأول: بداية الكابوس\n")
    assert "\n«مرحبًا»، قال.\nثم صمت.\n\n***\n\n" in text
    assert f"[{MARK}] كتبت الآلة هذا." in text
    assert report.chapters == 2 and report.paragraphs == 4


# --- DOCX --------------------------------------------------------------------------------


def _in_order(element, order):
    tags = [child.tag for child in element]
    positions = [order.index(t.replace(f"{{{element.nsmap['w']}}}", "w:")) for t in tags]
    return positions == sorted(positions)


def test_docx_is_right_to_left(conn, tmp_path):
    pid = make_novel(conn)
    export(conn, pid, "docx", tmp_path / "book.docx")
    doc = docx.Document(str(tmp_path / "book.docx"))
    paragraphs = doc.paragraphs
    assert paragraphs, "empty document"
    for p in paragraphs:
        ppr = p._p.pPr
        assert ppr is not None and ppr.find(qn("w:bidi")) is not None, p.text
        assert _in_order(ppr, _PPR), p.text
        assert p.alignment in (1, 3), p.text  # centered or justified: same in RTL and LTR
        for run in p.runs:
            rpr = run._r.rPr
            assert rpr.find(qn("w:rtl")) is not None, run.text
            assert rpr.find(qn("w:rFonts")).get(qn("w:cs")) == "Amiri"
            assert rpr.find(qn("w:lang")).get(qn("w:bidi")) == "ar-SA"
            assert _in_order(rpr, _RPR), run.text
    assert doc.sections[0]._sectPr.find(qn("w:bidi")) is not None
    normal = doc.styles["Normal"].element
    assert normal.pPr.find(qn("w:bidi")) is not None  # text typed later is RTL too
    assert normal.rPr.find(qn("w:rtl")) is not None
    texts = [p.text for p in paragraphs]
    assert texts[:3] == ["ظل العبد", "Shadow Slave — Guiltythree", "الفصل الأول: بداية الكابوس"]
    assert "«مرحبًا»، قال.\nثم صمت." in texts  # line break kept, dialogue untouched
    assert "***" in texts
    marked = next(p for p in paragraphs if "كتبت الآلة" in p.text)
    assert marked.runs[0].text == f"[{MARK}] "  # the marker comes first (rightmost)
    headings = [p for p in paragraphs if p.style.name == "Heading 1"]
    assert [h.text for h in headings] == ["الفصل الأول: بداية الكابوس", "Chapter 2"]
    assert all(h.paragraph_format.page_break_before for h in headings)
    assert doc.core_properties.language == "ar"


# --- EPUB --------------------------------------------------------------------------------

NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "x": "http://www.w3.org/1999/xhtml",
    "ops": "http://www.idpf.org/2007/ops",
}


def check_epub(path: Path) -> dict:
    """Structural checks of the OCF container and EPUB 3 package (what epubcheck
    would reject first). Returns the parsed XHTML documents by name."""
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        infos = z.infolist()
        first = infos[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        assert first.extra == b"" and z.read("mimetype") == b"application/epub+zip"
        names = {i.filename for i in infos}
        container = ET.fromstring(z.read("META-INF/container.xml"))
        rootfile = container.find(".//c:rootfile", NS)
        assert rootfile.get("media-type") == "application/oebps-package+xml"
        opf_path = rootfile.get("full-path")
        base = opf_path.rsplit("/", 1)[0] + "/"
        opf = ET.fromstring(z.read(opf_path))
        assert opf.get("version") == "3.0"
        uid = opf.get("unique-identifier")
        meta = opf.find("opf:metadata", NS)
        assert meta.find(f"dc:identifier[@id='{uid}']", NS).text.startswith("urn:uuid:")
        assert meta.find("dc:title", NS).text
        assert meta.find("dc:language", NS).text == "ar"
        modified = meta.find("opf:meta[@property='dcterms:modified']", NS).text
        assert len(modified) == 20 and modified.endswith("Z")
        items = opf.findall("opf:manifest/opf:item", NS)
        ids = [i.get("id") for i in items]
        assert len(ids) == len(set(ids))
        hrefs = {base + i.get("href") for i in items}
        assert hrefs <= names, hrefs - names  # every manifest item exists
        extra = names - hrefs - {"mimetype", "META-INF/container.xml", opf_path}
        assert not extra, extra  # and every file is in the manifest
        nav = [i for i in items if "nav" in (i.get("properties") or "").split()]
        assert len(nav) == 1
        spine = opf.find("opf:spine", NS)
        assert spine.get("page-progression-direction") == "rtl"
        assert {r.get("idref") for r in spine} <= set(ids)
        docs = {}
        for item in items:
            if item.get("media-type") == "application/xhtml+xml":
                root = ET.fromstring(z.read(base + item.get("href")))  # well-formed XML
                assert root.get("dir") == "rtl"
                assert root.get("{http://www.w3.org/XML/1998/namespace}lang") == "ar"
                assert root.find("x:head/x:title", NS).text
                docs[item.get("href")] = root
        toc = docs[nav[0].get("href")].find(".//x:nav[@ops:type='toc']", NS)
        for a in toc.iterfind(".//x:a", NS):
            assert base + a.get("href").split("#")[0] in names
        fonts = [i for i in items if i.get("media-type") == "font/woff"]
        assert {f.get("href").rsplit("/", 1)[1] for f in fonts} == set(FONT_FILES)
        for f in fonts:
            assert z.read(base + f.get("href"))[:4] == b"wOFF"
        css = z.read(base + "style.css").decode("utf-8")
        assert 'font-family: "Amiri"' in css and "direction: rtl" in css
        for f in FONT_FILES:
            assert f'url("fonts/{f}")' in css
    return docs


def test_epub_is_valid_rtl_with_amiri(conn, tmp_path):
    pid = make_novel(conn)
    path = tmp_path / "book.epub"
    export(conn, pid, "epub", path)
    docs = check_epub(path)
    chapter = docs["chapter-001.xhtml"]
    texts = ["".join(p.itertext()) for p in chapter.iterfind(".//x:p", NS)]
    assert "استيقظ صني." in texts and "***" in texts
    assert "«مرحبًا»، قال.ثم صمت." in texts  # <br/> between the two lines
    assert f"{MARK}كتبت الآلة هذا." in texts
    assert chapter.find(".//x:h1", NS).text == "الفصل الأول: بداية الكابوس"
    marked = chapter.find(".//x:p[@class='unreviewed']/x:span[@class='mark']", NS)
    assert marked is not None
    toc = [a.text for a in docs["nav.xhtml"].iterfind(".//x:a", NS)]
    assert toc == ["الفصل الأول: بداية الكابوس", "Chapter 2"]


def test_epub_identifier_is_stable(conn, tmp_path):
    pid = make_novel(conn)
    ids = []
    for name in ("a.epub", "b.epub"):
        export(conn, pid, "epub", tmp_path / name)
        with zipfile.ZipFile(tmp_path / name) as z:
            opf = ET.fromstring(z.read("OEBPS/content.opf"))
        ids.append(opf.find(".//dc:identifier", NS).text)
    assert ids[0] == ids[1]


@pytest.mark.skipif(shutil.which("epubcheck") is None, reason="epubcheck not installed")
def test_epubcheck(conn, tmp_path):
    pid = make_novel(conn)
    export(conn, pid, "epub", tmp_path / "book.epub")
    result = subprocess.run(
        ["epubcheck", str(tmp_path / "book.epub")], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_epub_escapes_markup(conn, tmp_path):
    p = db.create_project(conn, "A & B <x>")
    ch = db.create_chapter(conn, p.id, "C", segment_chapter("Text."))
    (seg,) = db.list_segments(conn, ch.id)
    db.save_final_text(conn, seg.id, "أ < ب & ج", "approved")
    export(conn, p.id, "epub", tmp_path / "x.epub")
    docs = check_epub(tmp_path / "x.epub")
    assert "أ < ب & ج" in ["".join(x.itertext()) for x in docs["chapter-001.xhtml"].iter()]


def test_docx_builds_for_an_empty_chapter(conn):
    p = db.create_project(conn, "P")
    db.create_chapter(conn, p.id, "Empty", [])
    assert build_docx(collect(conn, p.id)).paragraphs[-1].text == "Empty"


# --- CLI and API -------------------------------------------------------------------------


def test_cli_export(tmp_path, capsys):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = make_novel(conn)
    out = tmp_path / "out"
    out.mkdir()
    args = ["--db", str(path), "export", "-p", str(pid), "--format", "epub", "--out", str(out)]
    assert cli.main([*args, "--from", "1", "--to", "1"]) == 0
    written = out / "ظل العبد (1).epub"
    check_epub(written)
    captured = capsys.readouterr()
    assert "chapters 1–1" in captured.out
    assert "1 unreviewed (marked)" in captured.err and "1 not translated" in captured.err
    assert cli.main([*args, "--from", "3"]) == 1
    assert "range" in capsys.readouterr().err


def test_api_export(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = make_novel(conn)
    client = TestClient(create_app(Settings(db_path=path)))
    target = tmp_path / "novel"
    r = client.post(
        f"/projects/{pid}/export",
        json={"format": "docx", "path": str(target), "unreviewed": "omit"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == str(target.with_suffix(".docx")) and body["omitted"] == 1
    docx.Document(body["path"])
    bad = client.post(f"/projects/{pid}/export", json={"format": "txt", "path": "rel.txt"})
    assert bad.status_code == 422
    rng = client.post(
        f"/projects/{pid}/export", json={"format": "txt", "path": str(target), "first": 5}
    )
    assert rng.status_code == 422 and "range" in rng.json()["detail"]
    assert (
        client.post("/projects/99/export", json={"format": "txt", "path": str(target)}).status_code
        == 404
    )


def test_api_export_preview(tmp_path):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = make_novel(conn)
    client = TestClient(create_app(Settings(db_path=path)))
    r = client.get(f"/projects/{pid}/export/preview", params={"format": "docx", "last": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["file_name"], body["unreviewed"], body["untranslated"]) == (
        "ظل العبد (1).docx",
        1,
        1,
    )
    assert not list(tmp_path.glob("*.docx"))  # nothing written
    assert client.get(f"/projects/{pid}/export/preview", params={"first": 3}).status_code == 422
