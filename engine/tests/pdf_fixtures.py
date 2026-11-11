"""Build tiny PDFs in tests (no PDF library needed to write them).

A "text" page draws lines in Helvetica (so it has a text layer); a "scan" page
only paints an RGB image (no text layer), like a scanned book page.
"""

from __future__ import annotations

import zlib


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[dict]) -> bytes:
    """pages: [{"lines": [...]}, or {"scan": (width, height)}] -> PDF bytes."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = add(b"")  # filled in below
    pages_obj = add(b"")
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for page in pages:
        resources = f"/Font << /F1 {font} 0 R >>"
        if "lines" in page:
            ops = ["BT /F1 12 Tf 16 TL 72 740 Td"]
            for line in page["lines"]:
                ops.append(f"({_escape(line)}) Tj T*")
            ops.append("ET")
            content = "\n".join(ops).encode("latin-1")
        else:
            w, h = page["scan"]
            pixels = bytes(
                (x * 7 + y * 3) % 256 for y in range(h) for x in range(w) for _ in range(3)
            )
            data = zlib.compress(pixels)
            image = add(
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
                f"/Length {len(data)} >>\nstream\n".encode()
                + data
                + b"\nendstream"
            )
            resources += f" /XObject << /Im1 {image} 0 R >>"
            content = b"q 468 0 0 600 72 120 cm /Im1 Do Q"
        stream = add(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
        kids.append(
            add(
                f"<< /Type /Page /Parent {pages_obj} 0 R /MediaBox [0 0 612 792] "
                f"/Resources << {resources} >> /Contents {stream} 0 R >>".encode()
            )
        )
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages_obj} 0 R >>".encode()
    objects[pages_obj - 1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    ).encode()

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\n"
    out += f"{trailer}startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


TEXT_PAGE = {
    "lines": [
        "It was a bright cold day in April, and the clocks were striking",
        "thirteen. Sunny walked home slowly, thinking about the old policeman",
        "and the strange words he had said.",
        "",
        "Nobody was waiting for him at the door.",
    ]
}
