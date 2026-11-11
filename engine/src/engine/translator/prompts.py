"""Prompt construction for literary EN→AR translation, and parsing of the reply.

Paragraphs are sent with numbered markers ``[[1]]``, ``[[2]]``… so that a batched
reply can be split back into per-segment translations.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

SYSTEM_PROMPT = """\
أنت مترجم أدبي محترف تنقل الروايات من الإنجليزية إلى العربية الفصحى المعاصرة.

قواعد الترجمة:
١. ترجم المعنى لا الألفاظ: أعد صياغة الجملة بأسلوب عربي طبيعي سلس، وتجنّب الترجمة الحرفية والتراكيب الإنجليزية المنقولة.
٢. اكتب بفصحى أدبية رصينة سهلة القراءة، بلا تكلّف ولا ألفاظ مهجورة.
٣. حافظ على نبرة المؤلف وأسلوبه وإيقاعه: السخرية تبقى سخرية، والجدّ يبقى جدًّا.
٤. ضع كلام الشخصيات (الحوار) بين علامتي التنصيص « ».
٥. انقل أسماء الأعلام (الأشخاص والأماكن) صوتيًا بالحروف العربية ولا تترجم معناها، والتزم بالصيغة نفسها في كل مرة.
٦. لا تحذف شيئًا من النص ولا تضف إليه شرحًا أو حواشي.
٧. أعد الترجمة العربية فقط، دون أي مقدمة أو تعليق أو إعادة للنص الإنجليزي.

تنسيق الإدخال والإخراج:
تسبق كلَّ فقرة علامةٌ مثل [[1]]. ترجم كل فقرة على حدة، واكتب قبل ترجمتها العلامة نفسها \
في سطر مستقل وبالترتيب نفسه، دون دمج الفقرات أو تقسيمها."""

USER_PREFIX = "ترجم الفقرات التالية إلى العربية:"

# \d matches Arabic-Indic digits too, in case the model localises the markers.
_MARKER_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]")


class MarkerMismatchError(ValueError):
    """The model's reply did not contain exactly the expected paragraph markers."""


def build_system_prompt(context: str = "") -> str:
    """Base instructions, plus the novel-memory block (names, terms, phrases,
    style rules, previous-chapter summary) built by ``engine.memory.context``."""
    return f"{SYSTEM_PROMPT}\n\n{context}" if context else SYSTEM_PROMPT


def format_paragraphs(paragraphs: Sequence[str]) -> str:
    return "\n\n".join(f"[[{i}]]\n{p}" for i, p in enumerate(paragraphs, start=1))


NEIGHBOUR_CHARS = 500  # longer neighbours are shortened, to keep the prompt small


def _clip(text: str) -> str:
    return text if len(text) <= NEIGHBOUR_CHARS else text[:NEIGHBOUR_CHARS].rsplit(" ", 1)[0] + " …"


def format_surroundings(
    before_source: str | None, before_translation: str | None, after_source: str | None
) -> str:
    """Neighbouring paragraphs, for understanding only (not to be translated)."""
    lines = []
    if before_source:
        lines.append(f"الفقرة السابقة: {_clip(before_source)}")
        if before_translation:
            lines.append(f"وترجمتها المعتمدة: {_clip(before_translation)}")
    if after_source:
        lines.append(f"الفقرة التالية: {_clip(after_source)}")
    if not lines:
        return ""
    return "سياق للفهم فقط (لا تترجمه ولا تُعِده):\n" + "\n".join(lines)


def build_messages(
    paragraphs: Sequence[str], context: str = "", reminder: str = "", surroundings: str = ""
) -> list[dict[str, str]]:
    """Chat messages for translating ``paragraphs`` (in order) in one request.
    ``surroundings`` (neighbouring paragraphs) goes before the text; ``reminder``
    is appended to the user message (used for consistency retries)."""
    if not paragraphs:
        raise ValueError("paragraphs must not be empty")
    user = f"{USER_PREFIX}\n\n{format_paragraphs(paragraphs)}"
    if surroundings:
        user = f"{surroundings}\n\n{user}"
    if reminder:
        user += f"\n\n{reminder}"
    return [
        {"role": "system", "content": build_system_prompt(context)},
        {"role": "user", "content": user},
    ]


def parse_translation(reply: str, expected: int) -> list[str]:
    """Split a marked reply into ``expected`` translations, in order.

    For a single paragraph, markers are optional and stray ones are removed.
    Raises MarkerMismatchError if markers are missing, duplicated or out of order.
    """
    reply = reply.strip()
    if expected == 1:
        # Nothing to split: ignore whatever markers the model did (or didn't) write.
        text = _MARKER_RE.sub("", reply).strip()
        if not text:
            raise MarkerMismatchError("empty translation")
        return [text]
    matches = list(_MARKER_RE.finditer(reply))
    if not matches:
        raise MarkerMismatchError(f"no markers found, expected {expected}")
    numbers = [int(m.group(1)) for m in matches]
    if numbers != list(range(1, expected + 1)):
        raise MarkerMismatchError(f"expected markers 1..{expected}, got {numbers}")
    texts = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(reply)
        text = reply[m.end() : end].strip()
        if not text:
            raise MarkerMismatchError(f"empty translation for marker {numbers[i]}")
        texts.append(text)
    return texts
