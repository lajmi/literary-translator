import docx
import pytest

from engine.fileio import UnsupportedFileError, load_chapter


def test_txt_utf8_with_bom_and_crlf(tmp_path):
    p = tmp_path / "chapter1.txt"
    p.write_bytes("﻿“Hello,” said Élise.\r\n\r\nNext.\r\n".encode())
    title, text = load_chapter(p)
    assert title == "chapter1"
    assert text == "“Hello,” said Élise.\n\nNext.\n"


def test_txt_cp1252_fallback(tmp_path):
    p = tmp_path / "old.txt"
    p.write_bytes("\x93Quoted\x94 caf\xe9".encode("latin-1"))
    _, text = load_chapter(p)
    assert text == "“Quoted” café"


def test_docx(tmp_path):
    p = tmp_path / "Chapter 2.docx"
    document = docx.Document()
    document.add_paragraph("First paragraph.")
    document.add_paragraph("")
    document.add_paragraph("“Second,” she said.")
    document.save(str(p))
    title, text = load_chapter(p)
    assert title == "Chapter 2"
    assert text == "First paragraph.\n\n“Second,” she said."


def test_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_chapter(tmp_path / "missing.txt")
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"%PDF")
    with pytest.raises(UnsupportedFileError):
        load_chapter(bad)
