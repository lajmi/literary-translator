import pytest

from engine.translator.prompts import (
    SYSTEM_PROMPT,
    GlossaryEntry,
    MarkerMismatchError,
    build_messages,
    build_system_prompt,
    parse_translation,
)


def test_system_prompt_covers_the_rules():
    for needle in ["المعنى لا الألفاظ", "الفصحى", "نبرة المؤلف", "« »", "صوتيًا", "فقط"]:
        assert needle in SYSTEM_PROMPT


def test_build_messages_structure_and_markers():
    msgs = build_messages(["Hello.", "“Hi,” she said."])
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert msgs[0]["content"] == SYSTEM_PROMPT
    user = msgs[1]["content"]
    assert "[[1]]\nHello." in user
    assert "[[2]]\n“Hi,” she said." in user
    assert user.index("[[1]]") < user.index("[[2]]")


def test_empty_paragraphs_rejected():
    with pytest.raises(ValueError):
        build_messages([])


def test_glossary_and_style_rules_injected():
    prompt = build_system_prompt(
        glossary=[
            GlossaryEntry("Mr. Darcy", "السيد دارسي"),
            GlossaryEntry("Longbourn", "لونغبورن", "اسم ضيعة"),
        ],
        style_rules=["استخدم الجمل القصيرة"],
    )
    assert "- Mr. Darcy ← السيد دارسي" in prompt
    assert "- Longbourn ← لونغبورن (اسم ضيعة)" in prompt
    assert "- استخدم الجمل القصيرة" in prompt
    assert prompt.startswith(SYSTEM_PROMPT)


def test_no_optional_sections_when_empty():
    assert build_system_prompt() == SYSTEM_PROMPT


def test_parse_marked_reply():
    reply = "[[1]]\nالفقرة الأولى.\n\n[[2]]\n«مرحبًا»، قالت.\n"
    assert parse_translation(reply, 2) == ["الفقرة الأولى.", "«مرحبًا»، قالت."]


def test_parse_arabic_indic_digits_and_inline_markers():
    assert parse_translation("[[١]] أ\n[[٢]] ب", 2) == ["أ", "ب"]


def test_parse_single_without_marker():
    assert parse_translation("  نص واحد  ", 1) == ["نص واحد"]


@pytest.mark.parametrize(
    "reply",
    ["[[1]]\nأ", "[[1]]\nأ\n[[1]]\nب", "[[2]]\nأ\n[[1]]\nب", "[[1]]\n\n[[2]]\nب", "بلا علامات"],
)
def test_parse_mismatch(reply):
    with pytest.raises(MarkerMismatchError):
        parse_translation(reply, 2)
