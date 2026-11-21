"""DOCX export (python-docx), right-to-left throughout.

RTL in Word needs three things, all set here: ``<w:bidi/>`` on every paragraph
(and in the Normal/heading styles, so text typed later is RTL too), ``<w:rtl/>``
plus a complex-script font and size on every run (Arabic is rendered with the
``cs`` font, not the Latin one), and ``<w:bidi/>`` on the section (page order).
Alignment is "justified" or "centered", which mean the same in both directions.
The font is Amiri; Word falls back to another Arabic font if it isn't installed.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from engine.export import MARK, Block, Book

FONT = "Amiri"
BODY_PT = 14
UNREVIEWED_COLOR = RGBColor(0x6B, 0x6B, 0x6B)


def _names(text: str) -> list[str]:
    return text.split()


# Child order of w:pPr, w:rPr and w:sectPr (ECMA-376); Word rejects other orders.
_PPR = _names(
    "w:pStyle w:keepNext w:keepLines w:pageBreakBefore w:framePr w:widowControl w:numPr "
    "w:suppressLineNumbers w:pBdr w:shd w:tabs w:suppressAutoHyphens w:kinsoku w:wordWrap "
    "w:overflowPunct w:topLinePunct w:autoSpaceDE w:autoSpaceDN w:bidi w:adjustRightInd "
    "w:snapToGrid w:spacing w:ind w:contextualSpacing w:mirrorIndents w:suppressOverlap "
    "w:jc w:textDirection w:textAlignment w:textboxTightWrap w:outlineLvl w:divId "
    "w:cnfStyle w:rPr w:sectPr w:pPrChange"
)
_RPR = _names(
    "w:rStyle w:rFonts w:b w:bCs w:i w:iCs w:caps w:smallCaps w:strike w:dstrike "
    "w:outline w:shadow w:emboss w:imprint w:noProof w:snapToGrid w:vanish w:webHidden "
    "w:color w:spacing w:w w:kern w:position w:sz w:szCs w:highlight w:u w:effect w:bdr "
    "w:shd w:fitText w:vertAlign w:rtl w:cs w:em w:lang w:eastAsianLayout w:specVanish "
    "w:oMath"
)
_SECTPR = _names(
    "w:headerReference w:footerReference w:footnotePr w:endnotePr w:type w:pgSz w:pgMar "
    "w:paperSrc w:pgBorders w:lnNumType w:pgNumType w:cols w:formProt w:vAlign "
    "w:noEndnote w:titlePg w:textDirection w:bidi w:rtlGutter w:docGrid w:printerSettings "
    "w:sectPrChange"
)


def _child(parent, tag: str, order: list[str]):
    """The ``tag`` child of ``parent``, created at its schema position if missing."""
    found = parent.find(qn(tag))
    if found is None:
        found = OxmlElement(tag)
        parent.insert_element_before(found, *order[order.index(tag) + 1 :])
    return found


def _rtl_ppr(ppr) -> None:
    _child(ppr, "w:bidi", _PPR)


def _rtl_rpr(rpr, size_pt: float | None = None) -> None:
    fonts = _child(rpr, "w:rFonts", _RPR)
    for attr in ("w:ascii", "w:hAnsi", "w:cs"):
        fonts.set(qn(attr), FONT)
    _child(rpr, "w:rtl", _RPR)
    if size_pt is not None:
        _child(rpr, "w:szCs", _RPR).set(qn("w:val"), str(int(size_pt * 2)))
    _child(rpr, "w:lang", _RPR).set(qn("w:bidi"), "ar-SA")


def _style_rtl(style, size_pt: float, bold: bool = False) -> None:
    style.font.name = FONT
    style.font.size = Pt(size_pt)
    style.font.bold = bold
    style.font.color.rgb = RGBColor(0, 0, 0)
    _rtl_ppr(style.element.get_or_add_pPr())
    rpr = style.element.get_or_add_rPr()
    _rtl_rpr(rpr, size_pt)
    if bold:
        _child(rpr, "w:bCs", _RPR)


def _paragraph(doc, text: str, style: str | None = None, align=WD_ALIGN_PARAGRAPH.JUSTIFY):
    p = doc.add_paragraph(style=style)
    p.alignment = align
    _rtl_ppr(p._p.get_or_add_pPr())
    lines = text.split("\n")
    for i, line in enumerate(lines):
        run = p.add_run(line)
        _rtl_rpr(run._r.get_or_add_rPr())
        if i < len(lines) - 1:
            run.add_break()
    return p


def _block(doc, block: Block) -> None:
    if block.kind == "scene_break":
        _paragraph(doc, block.text, align=WD_ALIGN_PARAGRAPH.CENTER)
    elif block.kind == "heading":
        _paragraph(doc, block.text, "Heading 2", WD_ALIGN_PARAGRAPH.CENTER)
    elif block.kind == "missing":
        p = _paragraph(doc, block.text, align=WD_ALIGN_PARAGRAPH.CENTER)
        for run in p.runs:
            run.font.color.rgb = UNREVIEWED_COLOR
    else:
        p = _paragraph(doc, block.text)
        if block.unreviewed:
            for run in p.runs:
                run.font.color.rgb = UNREVIEWED_COLOR
            first = p.runs[0]._r
            marker = p.add_run(f"[{MARK}] ")
            marker.font.size = Pt(BODY_PT * 0.75)
            _rtl_rpr(marker._r.get_or_add_rPr(), BODY_PT * 0.75)  # szCs: Arabic size
            marker.font.color.rgb = UNREVIEWED_COLOR
            first.addprevious(marker._r)  # the marker comes first (rightmost)


def build_docx(book: Book):
    doc = Document()
    styles = doc.styles
    _style_rtl(styles["Normal"], BODY_PT)
    styles["Normal"].paragraph_format.space_after = Pt(6)
    _style_rtl(styles["Title"], 28, bold=True)
    _style_rtl(styles["Subtitle"], 16)
    _style_rtl(styles["Heading 1"], 20, bold=True)
    _style_rtl(styles["Heading 2"], 16, bold=True)
    section = doc.sections[0]
    _child(section._sectPr, "w:bidi", _SECTPR)
    props = doc.core_properties
    props.title = book.title
    props.author = book.author
    props.language = "ar"

    _paragraph(doc, book.title, "Title", WD_ALIGN_PARAGRAPH.CENTER)
    byline = " — ".join(x for x in (book.original_title, book.author) if x)
    if byline:
        _paragraph(doc, byline, "Subtitle", WD_ALIGN_PARAGRAPH.CENTER)
    for chapter in book.chapters:
        heading = _paragraph(doc, chapter.title, "Heading 1", WD_ALIGN_PARAGRAPH.CENTER)
        heading.paragraph_format.page_break_before = True
        for block in chapter.blocks:
            _block(doc, block)
    return doc


def write_docx(book: Book, path: Path) -> None:
    build_docx(book).save(str(path))
