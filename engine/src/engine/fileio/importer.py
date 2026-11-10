"""Load chapter text from TXT or DOCX files. Output is always a Python str with
``\\n`` newlines and paragraphs separated by blank lines."""

from __future__ import annotations

from pathlib import Path

import docx

SUPPORTED_SUFFIXES = (".txt", ".docx")
# Images go through OCR (engine.ocr), not load_chapter. Only PNG can be decoded
# with the standard library, which tall images need for tiling.
IMAGE_SUFFIX = ".png"
OTHER_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")


class UnsupportedFileError(ValueError):
    pass


def read_txt(path: Path) -> str:
    """Read a text file as UTF-8 (BOM tolerated). Falls back to cp1252 for legacy
    Windows-encoded files, which never fails to decode."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_docx(path: Path) -> str:
    """Body paragraphs of a .docx, empty ones dropped, joined by blank lines."""
    document = docx.Document(str(path))
    paragraphs = [p.text.strip() for p in document.paragraphs]
    return "\n\n".join(p for p in paragraphs if p)


def is_png(path: Path | str) -> bool:
    return Path(path).suffix.lower() == IMAGE_SUFFIX


def load_chapter(path: Path | str) -> tuple[str, str]:
    """Return ``(title, text)``; the title defaults to the file name stem."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"No such file: {path}")
    suffix = path.suffix.lower()
    if suffix == ".txt":
        text = read_txt(path)
    elif suffix == ".docx":
        text = read_docx(path)
    elif suffix in OTHER_IMAGE_SUFFIXES:
        raise UnsupportedFileError(
            f"Only PNG images can be imported; convert {path.name} to PNG first"
        )
    else:
        raise UnsupportedFileError(
            f"Unsupported file type {suffix!r}; expected one of {SUPPORTED_SUFFIXES}"
        )
    return path.stem, text
