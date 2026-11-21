"""Phase 5: learning from edits — edit pairs, statistics, learned suggestions,
example retrieval (mocked embeddings), the API, the CLI and the experiment."""

import asyncio
import sqlite3
from contextlib import closing

import pytest
from conftest import FakeOllama, fake_embedding, marked_reply
from fastapi.testclient import TestClient

from engine import cli, db, pipeline
from engine.api import create_app
from engine.config import Settings
from engine.memory import consistency, learning, store
from engine.memory.context import Memory, build_context
from engine.memory.examples import (
    Example,
    ExampleFinder,
    ExampleIndex,
    embed_pending,
    pack,
    pending,
    unpack,
)
from engine.memory.learning import (
    edit_distance,
    english_counterpart,
    substitutions,
    words,
)
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import Segment, segment_chapter

# --- helpers ----------------------------------------------------------------


def make_chapter(conn, pid, title, paragraphs):
    return db.create_chapter(conn, pid, title, segment_chapter("\n\n".join(paragraphs)))


def draft_and_approve(conn, seg_id, machine, final=None):
    """Machine draft (model revision), then the user's text (if any), approved."""
    db.save_machine_text(conn, seg_id, machine, model="gemma3:12b")
    if final is None:
        db.set_status(conn, seg_id, "approved")
    else:
        db.save_final_text(conn, seg_id, final, "approved")


def ids(conn, chapter_id):
    return [s.id for s in db.list_segments(conn, chapter_id)]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


# --- edit pairs ----------------------------------------------------------------


def test_edit_pairs_follow_the_revisions(conn):
    pid = db.create_project(conn, "P").id
    ch = make_chapter(conn, pid, "C1", ["One.", "Two.", "Three.", "Four.", "Five."])
    a, b, c, d, e = ids(conn, ch.id)
    draft_and_approve(conn, a, "واحد", "واحد.")  # edited
    draft_and_approve(conn, b, "اثنان")  # approved as is
    db.save_final_text(conn, c, "ثلاثة", "approved")  # typed by the user, no machine draft
    # edited, then the chapter is re-translated (machine_text changes, the user's text
    # stays on screen), then edited again: the pair starts from the draft first edited
    db.save_machine_text(conn, d, "أربع", model="m")
    db.save_final_text(conn, d, "أربعة")
    db.save_machine_text(conn, d, "اربعة جديدة", model="m")
    db.save_final_text(conn, d, "أربعةٌ", "approved")
    # explicit one-segment re-translation replaces the shown text, approved unchanged
    db.save_machine_text(conn, e, "خمس", model="m")
    db.save_final_text(conn, e, "خمسة")
    db.replace_with_machine_text(conn, e, "خمسة.", "m")
    db.set_status(conn, e, "approved")

    pairs = {p.segment_id: p for p in learning.edit_pairs(conn, project_id=pid)}
    assert set(pairs) == {a, d}
    assert (pairs[a].machine_text, pairs[a].final_text) == ("واحد", "واحد.")
    assert (pairs[d].machine_text, pairs[d].final_text) == ("أربع", "أربعةٌ")
    assert pairs[a].source_text == "One."

    every = {
        p.segment_id: p for p in learning.edit_pairs(conn, chapter_id=ch.id, changed_only=False)
    }
    assert set(every) == {a, b, d, e}  # c had no machine text
    assert not every[b].changed and not every[e].changed
    assert every[e].machine_text == "خمسة."


def test_unapproved_and_deleted_segments_are_ignored(conn):
    pid = db.create_project(conn, "P").id
    ch = make_chapter(conn, pid, "C1", ["One.", "Two."])
    a, b = ids(conn, ch.id)
    db.save_machine_text(conn, a, "واحد", model="m")
    db.save_final_text(conn, a, "واحدٌ")  # edited, not approved
    draft_and_approve(conn, b, "اثنان", "اثنين")
    db.delete_segment(conn, b)
    assert learning.edit_pairs(conn, project_id=pid) == []


# --- edit distance and stats ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "d"),
    [
        ("kitten", "sitting", 3),
        ("", "abc", 3),
        ("abc", "abc", 0),
        ("قال الشرطي", "قال الضابط", 4),
        ("x" * 500 + "a" + "y" * 500, "x" * 500 + "b" + "y" * 500, 1),
    ],
)
def test_edit_distance(a, b, d):
    assert edit_distance(a, b) == d
    assert edit_distance(b, a) == d


def test_chapter_stats(conn):
    pid = db.create_project(conn, "P").id
    c1 = make_chapter(conn, pid, "C1", ["One.", "Two."])
    c2 = make_chapter(conn, pid, "C2", ["Three.", "Four."])
    make_chapter(conn, pid, "C3", ["Five."])  # nothing approved
    a, b = ids(conn, c1.id)
    draft_and_approve(conn, a, "abcd", "abXd")  # 1 / 4
    draft_and_approve(conn, b, "abcd", "wxyz")  # 4 / 4
    x, _ = ids(conn, c2.id)
    draft_and_approve(conn, x, "abcdefgh")  # unchanged

    stats = learning.chapter_stats(conn, pid)
    assert [(s.number, s.approved, s.unchanged) for s in stats] == [(1, 2, 0), (2, 1, 1), (3, 0, 0)]
    assert stats[0].edit_rate == pytest.approx(5 / 8)
    assert stats[1].edit_rate == 0.0 and stats[1].unchanged_share == 1.0
    assert stats[2].edit_rate is None and stats[2].unchanged_share is None


# --- Arabic diff ----------------------------------------------------------------


def test_words_ignore_diacritics_and_punctuation():
    assert words("قالَ، «مرحبًا»!") == ["قال", "مرحبا"]


def test_substitutions():
    assert substitutions("قالَ الشرطيُّ: لا.", "قال الشرطي «لا»") == []  # marks only
    (sub,) = substitutions("نظر الشرطي العجوز إليه", "نظر الضابط العجوز إليه")
    assert (sub.machine, sub.final, sub.key) == ("الشرطي", "الضابط", "شرطي→ضابط")
    # shared clitics are removed from the key, so these count as one substitution
    (with_waw,) = substitutions("والشرطي واقف", "والضابط واقف")
    assert with_waw.key == sub.key
    # a 3-letter stem is kept: كان → كانت is not reduced to ان → انت
    assert substitutions("كان هناك", "كانت هناك")[0].key == "كان→كانت"
    # insertions, deletions and long rewrites are not substitutions
    assert substitutions("ذهب", "ذهب سريعا") == []
    assert substitutions("أ ب ج د هـ و", "ز ح ط ي ك ل") == []


def test_english_counterpart():
    sources = [
        "The old policeman sighed.",
        "Sunny looked at the old policeman.",
        "“No,” the old policeman said.",
    ]
    corpus = [*sources, "Sunny walked.", "The rain fell.", "Sunny sighed."]
    assert english_counterpart(sources, corpus) == "old policeman"
    assert english_counterpart(["He sighed.", "She ran."], corpus) is None


# --- learned suggestions ----------------------------------------------------------------


@pytest.fixture
def edited(conn):
    """Project with the same substitution (الشرطي → الضابط) in three approved edits,
    and another one in only two."""
    pid = db.create_project(conn, "P").id
    ch = make_chapter(
        conn,
        pid,
        "C1",
        [
            "The policeman sighed.",
            "Sunny looked at the policeman.",
            "The policeman nodded.",
            "He shrugged.",
            "She shrugged.",
        ],
    )
    a, b, c, d, e = ids(conn, ch.id)
    draft_and_approve(conn, a, "تنهد الشرطي.", "تنهد الضابط.")
    draft_and_approve(conn, b, "نظر صني إلى الشرطي.", "نظر صني إلى الضابط.")
    draft_and_approve(conn, c, "أومأ الشرطيُّ.", "أومأ الضابط.")
    draft_and_approve(conn, d, "هز كتفيه.", "رفع كتفيه.")
    draft_and_approve(conn, e, "هز كتفيه.", "رفع كتفيه.")
    return pid, [a, b, c, d, e]


def test_analyse_suggests_repeated_substitutions(conn, edited):
    pid, segs = edited
    (item,) = learning.analyse(conn, pid)
    assert (item.machine_ar, item.final_ar, item.count) == ("الشرطي", "الضابط", 3)
    assert item.examples == tuple(segs[:3])
    assert (item.kind, item.en) == ("phrasebook", "policeman")
    assert item.status == "suggested"
    # never auto-approved: nothing was added to the memory
    assert store.list_entries(conn, "phrasebook", pid) == []
    assert learning.for_segment(conn, segs[0]) == [item]
    assert learning.for_segment(conn, segs[3]) == []
    # a lower threshold also finds هز → رفع
    assert len(learning.analyse(conn, pid, min_count=2)) == 2


def test_analyse_kinds(conn):
    pid = db.create_project(conn, "P").id
    store.add(conn, store.Term(pid, "Spell", "التعويذة"))
    ch = make_chapter(
        conn, pid, "C1", [f"The Spell woke {n}." for n in ("Sunny", "Cassie", "Kai")]
        + ["Sunny moved fast.", "Cassie hurried.", "Kai went quickly."]
        + [f"Nephis walked, {n} said." for n in ("quietly", "slowly", "calmly")],
    )  # fmt: skip
    s = ids(conn, ch.id)
    for i in range(3):  # the approved term itself keeps being corrected
        draft_and_approve(conn, s[i], "أيقظت التعويذة الفتى", "أيقظت اللعنة الفتى")
    for i in range(3, 6):  # no shared English word: a style rule
        draft_and_approve(conn, s[i], "ركض بسرعة كبيرة", "ركض مسرعا جدا")
    for i in range(6, 9):  # a capitalised name shared by all sources: glossary
        draft_and_approve(conn, s[i], "مشت نيفس بهدوء", "مشت نيفيس بهدوء")
    found = {i.final_ar: i for i in learning.analyse(conn, pid)}
    spell = found["اللعنة"]  # an update of the approved term, not a new entry
    assert (spell.kind, spell.en, spell.target_kind) == ("update", "Spell", "glossary")
    assert (spell.target_old, spell.target_new) == ("التعويذة", "اللعنة")
    assert found["مسرعا جدا"].kind == "style" and found["مسرعا جدا"].en is None
    assert (found["نيفيس"].kind, found["نيفيس"].en) == ("glossary", "Nephis")


def test_known_memory_is_not_proposed_again(conn, edited):
    pid, _ = edited
    assert len(learning.analyse(conn, pid)) == 1
    alias = store.Alias("policeman", "الضابط")
    store.add(conn, store.Character(pid, "Sunny", "صني", "male", aliases=(alias,)))
    assert learning.analyse(conn, pid) == []  # and the pending one is cleared
    assert learning.list_learned(conn, pid) == []


def test_approve_and_reject(conn, edited):
    pid, _ = edited
    (item,) = learning.analyse(conn, pid)
    entry = learning.approve(conn, item.id)
    assert isinstance(entry, store.Phrase)
    assert (entry.project_id, entry.phrase_en, entry.phrase_ar) == (pid, "policeman", "الضابط")
    assert "الشرطي" in entry.notes
    assert learning.get_learned(conn, item.id).status == "approved"
    # once decided, a re-analysis neither re-proposes nor changes it
    assert learning.analyse(conn, pid) == []

    (other,) = learning.analyse(conn, pid, min_count=2)
    rule = learning.approve(conn, other.id, kind="style")
    assert isinstance(rule, store.StyleRule) and rule.rule_ar == "اكتب «رفع» بدلًا من «هز»."


def test_rejected_is_never_proposed_again(conn, edited):
    pid, _segs = edited
    (item,) = learning.analyse(conn, pid)
    learning.reject(conn, item.id)
    assert learning.analyse(conn, pid) == []
    assert learning.list_learned(conn, pid, "rejected")[0].id == item.id


def test_glossary_correction_updates_the_existing_term(conn):
    pid = db.create_project(conn, "P").id
    term = store.add(conn, store.Term(pid, "Spell", "التعويذة"))
    ch = make_chapter(conn, pid, "C1", ["The Spell.", "A Spell!", "Spell?"])
    for sid in ids(conn, ch.id):
        draft_and_approve(conn, sid, "التعويذة هنا", "اللعنة هنا")
    (item,) = learning.analyse(conn, pid)
    learning.approve(conn, item.id)
    assert store.get(conn, "glossary", term.id).term_ar == "اللعنة"
    # a style suggestion has no English: approving it as a glossary term needs one
    conn.execute(
        "INSERT INTO learned_suggestions (project_id, key, kind, machine_ar, final_ar, count) "
        "VALUES (?, 'x→y', 'style', 'x', 'y', 3)",
        (pid,),
    )
    lid = conn.execute("SELECT MAX(id) FROM learned_suggestions").fetchone()[0]
    with pytest.raises(store.InvalidEntryError):
        learning.approve(conn, lid, kind="glossary")
    assert learning.approve(conn, lid, kind="glossary", en="Curse").term_ar == "y"


def test_learned_suggestions_validated_by_triggers(conn):
    pid = db.create_project(conn, "P").id
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO learned_suggestions (project_id, key, kind, machine_ar, final_ar, count) "
            "VALUES (?, 'k', 'nonsense', 'a', 'b', 3)",
            (pid,),
        )


# --- embeddings and retrieval ----------------------------------------------------------------


def test_pack_normalises():
    v = unpack(pack([3.0, 4.0]))
    assert list(v) == pytest.approx([0.6, 0.8])


def approve_all(conn, chapter_id, arabic="ترجمة"):
    for s in db.list_segments(conn, chapter_id):
        draft_and_approve(conn, s.id, f"{arabic} {s.position}")


def test_embedding_is_incremental_and_on_cpu(conn):
    fake = FakeOllama()
    client = OllamaClient(model="bge-m3", transport=fake.transport)
    pid = db.create_project(conn, "P").id
    ch = make_chapter(conn, pid, "C1", ["The cup was cold.", "***", "The tea was bitter."])
    approve_all(conn, ch.id)
    assert len(pending(conn, "bge-m3", pid)) == 2  # the scene break is never embedded

    report = asyncio.run(embed_pending(conn, client, pid, batch=1))
    assert report.embedded == 2
    assert [r["input"] for r in fake.embed_requests] == [
        ["The cup was cold."],
        ["The tea was bitter."],
    ]
    assert all(r["options"] == {"num_gpu": 0} for r in fake.embed_requests)
    row = conn.execute("SELECT model, dim, length(vector) FROM segment_embeddings").fetchone()
    assert tuple(row) == ("bge-m3", 32, 32 * 4)

    assert asyncio.run(embed_pending(conn, client, pid)).embedded == 0  # nothing new
    assert len(pending(conn, "other-model", pid)) == 2  # another model: embed again
    new = db.insert_segment(conn, ch.id, "The cup was empty.", None)
    draft_and_approve(conn, new.id, "كان الكوب فارغًا")
    assert pending(conn, "bge-m3", pid) == [(new.id, "The cup was empty.")]


@pytest.fixture
def two_novels(conn):
    """Approved, embedded segments in two projects."""
    fake = FakeOllama()
    client = OllamaClient(model="bge-m3", transport=fake.transport)
    p1 = db.create_project(conn, "Novel 1").id
    p2 = db.create_project(conn, "Novel 2").id
    c1 = make_chapter(
        conn, p1, "C1", ["The old policeman sighed deeply.", "The rain fell on the city."]
    )
    c2 = make_chapter(
        conn,
        p2,
        "C1",
        ["The old policeman sighed again.", "The old policeman sighed deeply today."],
    )
    approve_all(conn, c1.id, "رواية1")
    approve_all(conn, c2.id, "رواية2")
    asyncio.run(embed_pending(conn, client))
    return p1, p2, c1, c2, client, fake


def test_search_same_novel_first_then_others(conn, two_novels):
    p1, p2, _c1, c2, _client, _ = two_novels
    index = ExampleIndex.load(conn, "bge-m3")
    assert len(index) == 4
    query = [fake_embedding("The old policeman sighed deeply.")]
    found = index.search(query, p1, k=3, threshold=0.5)
    assert [e.project_id for e in found] == [p1, p2, p2]
    assert found[0].source == "The old policeman sighed deeply." and found[0].similarity == 1.0
    assert found[1].similarity >= found[2].similarity
    # threshold, exclusions
    assert index.search(query, p1, threshold=0.99) == found[:1]
    own = found[0].segment_id
    assert own not in [e.segment_id for e in index.search(query, p1, exclude_segments=[own])]
    assert all(e.chapter_id != c2.id for e in index.search(query, p1, exclude_chapters=[c2.id]))


def test_finder_never_fails_a_translation(conn, two_novels):
    p1, *_ = two_novels
    down = OllamaClient(model="bge-m3", base_url="http://127.0.0.1:9")  # nothing listening
    finder = ExampleFinder(down, ExampleIndex.load(conn, "bge-m3"), p1)
    assert asyncio.run(finder(["The old policeman."])) == []
    assert "Cannot reach Ollama" in finder.error


def test_context_budget_drops_summary_then_examples_then_phrases():
    memory = Memory(
        phrases=(store.Phrase(None, "shrugged", "هز كتفيه"),),
        style_rules=("قاعدة",),
        previous_summary="ملخص " * 40,
    )
    examples = [
        Example(i, 1, 1, f"English example {i} " * 5, f"مثال عربي {i} " * 5, 0.9 - i / 10)
        for i in range(3)
    ]
    texts = ["He shrugged."]
    full = build_context(memory, texts, 10_000, examples)
    assert "أمثلة من ترجمات اعتمدها المترجم" in full.text and full.dropped == ()
    assert full.text.index("قواعد الأسلوب") < full.text.index("أمثلة") < full.text.index("ملخّص")
    tight = build_context(memory, texts, full.tokens - 50, examples)
    assert tight.dropped == ("summary",)
    tighter = build_context(memory, texts, tight.tokens - 30, examples)
    assert tighter.dropped == ("summary", "example:2")  # least similar first
    assert [e.segment_id for e in tighter.examples] == [0, 1]
    minimal = build_context(memory, texts, 1, examples)
    assert minimal.dropped[:4] == ("summary", "example:2", "example:1", "example:0")
    assert "phrase:shrugged" in minimal.dropped and "قاعدة" in minimal.text


def test_translate_chapter_injects_examples_but_never_the_segment_itself(conn, two_novels):
    p1, _, c1, _, client, _ = two_novels
    target = make_chapter(conn, p1, "C2", ["The old policeman sighed deeply."])
    first = db.list_segments(conn, c1.id)[0]
    chat = FakeOllama()
    finder = ExampleFinder(client, ExampleIndex.load(conn, "bge-m3"), p1, threshold=0.5)
    translator = OllamaClient(transport=chat.transport)

    async def run():
        return [
            ev
            async for ev in pipeline.translate_chapter(conn, translator, target.id, finder=finder)
        ]

    asyncio.run(run())
    (system,) = chat.system_prompts
    assert "أمثلة من ترجمات اعتمدها المترجم" in system
    assert f"- {first.source_text}\n  ← رواية1 0" in system
    assert system.index("رواية1") < system.index("رواية2")  # same novel first

    # re-translating an approved, embedded segment never uses itself as its example
    chat.system_prompts.clear()
    draft_and_approve(conn, db.list_segments(conn, target.id)[0].id, "مثال الهدف")
    asyncio.run(embed_pending(conn, client))
    finder = ExampleFinder(client, ExampleIndex.load(conn, "bge-m3"), p1, threshold=0.5)
    asyncio.run(
        anext(
            pipeline.translate_chapter(conn, translator, target.id, finder=finder, retranslate=True)
        )
    )
    seg = db.list_segments(conn, target.id)[0]
    found = asyncio.run(
        pipeline.chapter_examples(finder, {seg.position: seg.id})(
            [Segment(0, seg.source_text, "narration")]
        )
    )
    assert seg.id not in [e.segment_id for e in found] and found


# --- migration backup ----------------------------------------------------------------


def test_migration_backs_up_an_existing_database(tmp_path):
    path = tmp_path / "library.db"
    raw = sqlite3.connect(path)
    for version, sql in enumerate(db.MIGRATIONS[:7], start=1):
        raw.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
    raw.execute("INSERT INTO projects (title) VALUES ('Mine')")
    raw.commit()
    raw.close()

    conn = db.connect(path)
    assert db.schema_version(conn) == len(db.MIGRATIONS)
    conn.close()
    (backup,) = tmp_path.glob("library.db.bak-v7-*")
    old = sqlite3.connect(backup)
    assert old.execute("PRAGMA user_version").fetchone()[0] == 7
    assert old.execute("SELECT title FROM projects").fetchall() == [("Mine",)]
    old.close()
    # a new database, or one already up to date, is not backed up
    db.connect(tmp_path / "fresh.db").close()
    db.connect(path).close()
    assert len(list(tmp_path.glob("*.bak-*"))) == 1


# --- API ----------------------------------------------------------------


@pytest.fixture
def api(tmp_path):
    dbp = tmp_path / "learn.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    other = db.create_project(conn, "Other").id
    ch = make_chapter(
        conn,
        pid,
        "C1",
        ["The policeman sighed.", "Sunny saw the policeman.", "The policeman nodded.", "Rain."],
    )
    segs = ids(conn, ch.id)
    for sid, text in zip(
        segs[:3], ["تنهد الشرطي.", "رأى صني الشرطي.", "أومأ الشرطي."], strict=True
    ):
        db.save_machine_text(conn, sid, text, model="gemma3:12b")
    db.save_machine_text(conn, segs[3], "مطر.", model="gemma3:12b")
    conn.close()
    fake = FakeOllama(marked_reply)
    with TestClient(create_app(Settings(db_path=dbp), transport=fake.transport)) as c:
        yield c, pid, other, ch.id, segs, fake


def test_approval_embeds_and_learns_in_the_background(api):
    c, pid, other, chapter_id, segs, fake = api
    for sid in segs[:3]:
        text = c.get(f"/chapters/{chapter_id}").json()["segments"][segs.index(sid)]["machine_text"]
        r = c.patch(f"/segments/{sid}", json={"final_text": text.replace("الشرطي", "الضابط")})
        assert r.status_code == 200
    assert fake.embed_requests == []  # edits alone don't trigger anything
    for sid in segs:
        assert c.patch(f"/segments/{sid}", json={"status": "approved"}).status_code == 200
    assert fake.embed_requests  # TestClient runs background tasks before returning
    assert all(r["model"] == "bge-m3" and r["options"]["num_gpu"] == 0 for r in fake.embed_requests)

    learned = c.get(f"/projects/{pid}/learned").json()
    (item,) = learned
    assert (item["machine_ar"], item["final_ar"], item["count"], item["kind"]) == (
        "الشرطي", "الضابط", 3, "phrasebook"
    )  # fmt: skip
    assert item["examples"][0] == {
        "segment_id": segs[0],
        "chapter_id": chapter_id,
        "source": "The policeman sighed.",
        "machine": "تنهد الشرطي.",
        "final": "تنهد الضابط.",
    }
    assert [i["id"] for i in c.get(f"/segments/{segs[1]}/learned").json()] == [item["id"]]
    assert c.get(f"/segments/{segs[3]}/learned").json() == []

    stats = c.get(f"/projects/{pid}/stats").json()
    assert stats["approved"] == 4 and stats["unchanged"] == 1
    assert stats["chapters"][0]["number"] == 1 and stats["chapters"][0]["edit_rate"] > 0

    # isolation: another project's URL never reaches it
    assert c.post(f"/projects/{other}/learned/{item['id']}/approve").status_code == 404
    r = c.post(f"/projects/{pid}/learned/{item['id']}/approve", json={"ar": "الضابطُ"})
    assert r.status_code == 200
    assert r.json()["kind"] == "phrasebook" and r.json()["entry"]["phrase_ar"] == "الضابطُ"
    assert c.post(f"/projects/{pid}/learned/{item['id']}/approve").status_code == 409
    assert c.get(f"/projects/{pid}/learned").json() == []
    assert c.get(f"/projects/{pid}/learned?status=approved").json()[0]["status"] == "approved"


def test_example_window():
    from engine.api_learning import window

    text = "أ" * 100 + " قالَ الشرطيُّ " + "ب" * 100
    w = window(text, "الشرطي", width=10)
    assert w.startswith("… ") and w.endswith(" …") and "الشرطيُّ" in w
    assert window("قصير", "غير موجود") == "قصير"


def test_reject_analyse_embed_endpoints(api):
    c, pid, _, chapter_id, segs, _fake = api
    for sid in segs[:3]:
        seg = next(s for s in c.get(f"/chapters/{chapter_id}").json()["segments"] if s["id"] == sid)
        c.patch(
            f"/segments/{sid}",
            json={
                "final_text": seg["machine_text"].replace("الشرطي", "الضابط"),
                "status": "approved",
            },
        )
    (item,) = c.post(f"/projects/{pid}/learned/analyse").json()
    r = c.post(f"/projects/{pid}/learned/{item['id']}/reject")
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert c.post(f"/projects/{pid}/learned/analyse").json() == []
    assert c.post(f"/projects/{pid}/embed").json()["embedded"] == 0  # done after approvals
    assert c.get("/projects/999/stats").status_code == 404
    assert c.get("/settings").json()["embed_model"] == "bge-m3"


# --- CLI ----------------------------------------------------------------


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    """An approved chapter 1 (the experiment's target) and an approved chapter 2
    with a similar paragraph, embedded with the fake model."""
    fake = FakeOllama()
    monkeypatch.setattr(
        "engine.memory.examples.embed_client",
        lambda settings, transport=None: OllamaClient(model="bge-m3", transport=fake.transport),
    )
    dbp = tmp_path / "cli.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    c1 = make_chapter(conn, pid, "C1", ["The policeman sighed.", "The policeman nodded."])
    c2 = make_chapter(conn, pid, "C2", ["The policeman sighed again.", "The policeman left."])
    for ch in (c1, c2):
        for s in db.list_segments(conn, ch.id):
            draft_and_approve(
                conn, s.id, f"AR({s.source_text}) الشرطي", f"AR({s.source_text}) الضابط"
            )
    conn.close()
    return str(dbp), pid, c1.id, fake


def test_cli_embed_stats_learn_approve(cli_db, capsys, monkeypatch):
    dbp, pid, _, fake = cli_db
    monkeypatch.setattr(
        "engine.cli_learning.embed_client",
        lambda settings: OllamaClient(model="bge-m3", transport=fake.transport),
    )
    assert cli.main(["--db", dbp, "embed", "-p", str(pid)]) == 0
    assert "Embedded 4 segment(s) with bge-m3 on the CPU" in capsys.readouterr().out
    assert cli.main(["--db", dbp, "stats", "-p", str(pid)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[1].startswith("1\t2\t0 (0%)\t")
    assert cli.main(["--db", dbp, "learn", "-p", str(pid)]) == 0
    out = capsys.readouterr().out
    assert "l1\tphrasebook\tpoliceman ← «الشرطي» → «الضابط» (×4)" in out
    assert cli.main(["--db", dbp, "suggestions", str(pid)]) == 0
    assert "l1\tlearned phrasebook" in capsys.readouterr().out
    assert cli.main(["--db", dbp, "approve", "l1", "--ar", "الضابط"]) == 0
    assert "approved: phrasebook" in capsys.readouterr().out
    assert cli.main(["--db", dbp, "approve", "l99"]) == 1


def test_cli_compare_with_and_without_examples(cli_db, tmp_path, monkeypatch):
    dbp, _pid, chapter_id, fake = cli_db
    conn = db.connect(dbp)
    asyncio.run(embed_pending(conn, OllamaClient(model="bge-m3", transport=fake.transport)))
    conn.close()
    chat = FakeOllama()
    monkeypatch.setattr(
        "engine.cli.OllamaClient",
        lambda **kw: OllamaClient(**{**kw, "transport": chat.transport}),
    )
    out = tmp_path / "exp.md"
    args = ["--db", dbp, "--model", "qwen3:8b", "compare", str(chapter_id), "--out", str(out)]
    rc = cli.main([*args, "--with-examples", "--without-examples", "--batch-size", "1"])
    assert rc == 0
    report = out.read_text(encoding="utf-8")
    assert "Approved segments to score against: 2" in report
    assert "| A | `qwen3:8b` | 1 | off |" in report
    assert "| B | `qwen3:8b` | 1 | on (" in report
    # the chapter's own approved segments are hidden from retrieval: only chapter 2's
    prompts_with_examples = chat.system_prompts[2:]
    assert all("The policeman sighed.\n" not in p for p in prompts_with_examples)
    assert any("The policeman sighed again." in p for p in prompts_with_examples)
    assert "**Approved**" in report and "distance" in report


# --- learned updates of approved entries (Phase 6) -----------------------------------


def make_policeman(conn):
    """The user keeps replacing «العجوز» in the approved alias «الشرطي العجوز»."""
    pid = db.create_project(conn, "P").id
    old = store.Alias("the old policeman", "الشرطي العجوز")
    store.add(conn, store.Character(pid, "Officer Bo", "الضابط بو", "male", aliases=(old,)))
    ch = make_chapter(
        conn, pid, "C1",
        [f"The old policeman {v} at Sunny." for v in ("stared", "smiled", "nodded")],
    )  # fmt: skip
    for sid in ids(conn, ch.id):
        draft_and_approve(conn, sid, "نظر الشرطي العجوز إلى ساني", "نظر الشرطي الكهل إلى ساني")
    return pid


@pytest.fixture
def policeman(conn):
    return make_policeman(conn)


def test_edit_inside_an_approved_form_proposes_an_entry_update(conn, policeman):
    (item,) = learning.analyse(conn, policeman)
    assert (item.kind, item.machine_ar, item.final_ar) == ("update", "العجوز", "الكهل")
    assert (item.target_kind, item.target_en) == ("characters", "the old policeman")
    assert (item.target_old, item.target_new) == ("الشرطي العجوز", "الشرطي الكهل")


def test_approving_an_update_changes_the_alias_and_can_keep_the_old_form(conn, policeman):
    (item,) = learning.analyse(conn, policeman)
    entry = learning.approve(conn, item.id, keep_old=True)
    assert entry.aliases == (
        store.Alias("the old policeman", "الشرطي الكهل"),
        store.Alias("the old policeman", "الشرطي العجوز"),
    )
    memory = Memory(characters=(entry,))
    source = "The old policeman sighed."
    # the new form is the approved one; the old one is still accepted
    assert consistency.required_forms(memory, source) == [
        ("the old policeman", ("الشرطي الكهل", "الشرطي العجوز"))
    ]
    assert consistency.missing_forms(memory, source, "تنهد الشرطي العجوز") == []
    assert consistency.missing_forms(memory, source, "تنهد الشرطي القديم") == [
        ("the old policeman", "الشرطي الكهل")
    ]
    block = build_context(memory, [source]).text
    assert "الشرطي الكهل" in block and "العجوز" not in block  # the model sees the new form
    assert learning.analyse(conn, policeman) == []  # decided: not proposed again


def test_approving_an_update_without_keeping_the_old_form(conn, policeman):
    (item,) = learning.analyse(conn, policeman)
    entry = learning.approve(conn, item.id, ar="الشرطيّ الكهل")
    assert entry.aliases == (store.Alias("the old policeman", "الشرطيّ الكهل"),)


def test_update_of_a_name_and_of_a_term(conn):
    pid = db.create_project(conn, "P").id
    sunny = store.add(conn, store.Character(pid, "Sunny", "ساني", "male"))
    term = store.add(conn, store.Term(pid, "Nightmare Spell", "تعويذة الكابوس"))
    ch = make_chapter(
        conn, pid, "C1",
        [f"Sunny ran {n}." for n in "abc"] + [f"He feared the Nightmare Spell {n}." for n in "abc"],
    )  # fmt: skip
    s = ids(conn, ch.id)
    for sid in s[:3]:
        draft_and_approve(conn, sid, "ركض ساني مسرعا", "ركض صني مسرعا")
    for sid in s[3:]:
        draft_and_approve(conn, sid, "خشي تعويذة الكابوس", "خشي لعنة الكابوس")
    found = {i.target_en: i for i in learning.analyse(conn, pid)}
    assert (found["Sunny"].target_old, found["Sunny"].target_new) == ("ساني", "صني")
    spell = found["Nightmare Spell"]
    assert (spell.target_old, spell.target_new) == ("تعويذة الكابوس", "لعنة الكابوس")
    learning.approve(conn, found["Sunny"].id)
    learning.approve(conn, spell.id, keep_old=True)
    assert store.get(conn, "characters", sunny.id).name_ar == "صني"
    t = store.get(conn, "glossary", term.id)
    assert (t.term_ar, t.aliases) == ("لعنة الكابوس", ("تعويذة الكابوس",))


def test_update_keeps_the_forms_own_clitics(conn):
    pid = db.create_project(conn, "P").id
    store.add(conn, store.Term(pid, "Spell", "التعويذة"))
    ch = make_chapter(conn, pid, "C1", [f"By the Spell {n}." for n in "abc"])
    for sid in ids(conn, ch.id):  # «بالتعويذة» → «باللعنة»: key تعويذة→لعنة
        draft_and_approve(conn, sid, "هلك بالتعويذة", "هلك باللعنة")
    (item,) = learning.analyse(conn, pid)
    assert (item.kind, item.target_new) == ("update", "اللعنة")


def test_update_is_refused_if_the_entry_changed_and_can_become_a_new_entry(conn, policeman):
    (item,) = learning.analyse(conn, policeman)
    (c,) = store.list_entries(conn, "characters", policeman)
    store.update(conn, "characters", c.id, aliases=())
    with pytest.raises(store.InvalidEntryError, match="no longer"):
        learning.approve(conn, item.id)
    entry = learning.approve(conn, item.id, kind="phrasebook", en="old")
    assert isinstance(entry, store.Phrase) and entry.phrase_ar == "الكهل"


def test_learned_update_kind_needs_a_target(conn):
    pid = db.create_project(conn, "P").id
    with pytest.raises(sqlite3.IntegrityError, match="target"):
        conn.execute(
            "INSERT INTO learned_suggestions (project_id, key, kind, machine_ar, final_ar, count) "
            "VALUES (?, 'a→b', 'update', 'a', 'b', 3)",
            (pid,),
        )


def test_api_approves_an_update_keeping_the_old_form(tmp_path, monkeypatch):
    path = tmp_path / "lib.db"
    with closing(db.connect(path)) as conn:
        pid = make_policeman(conn)
    client = TestClient(create_app(Settings(db_path=path), transport=FakeOllama().transport))
    (item,) = client.post(f"/projects/{pid}/learned/analyse").json()
    assert (item["kind"], item["target_old"], item["target_new"]) == (
        "update", "الشرطي العجوز", "الشرطي الكهل",
    )  # fmt: skip
    r = client.post(f"/projects/{pid}/learned/{item['id']}/approve", json={"keep_old": True})
    assert r.status_code == 200, r.text
    assert [a["ar"] for a in r.json()["entry"]["aliases"]] == ["الشرطي الكهل", "الشرطي العجوز"]
