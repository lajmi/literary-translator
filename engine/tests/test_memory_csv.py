import pytest

from engine import db
from engine.memory import store
from engine.memory.csvio import CsvImportError, export_csv, import_csv
from engine.memory.store import Alias, Character, Phrase, StyleRule, Term


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "csv.db")
    yield c
    c.close()


def _keyfields(entries):
    return [
        {k: v for k, v in store.to_dict(e).items() if k not in ("id", "project_id")}
        for e in entries
    ]


def test_round_trip_every_kind(conn, tmp_path):
    a = db.create_project(conn, "A").id
    b = db.create_project(conn, "B").id
    store.add(
        conn,
        Character(
            a, "Sunny", "صني", "male",
            aliases=(Alias("Sunless", "صنلس"), Alias("the old policeman", "الشرطي العجوز")),
            description="بطل الرواية، فتى نحيل", notes='has "quotes", commas',
        ),
    )  # fmt: skip
    store.add(conn, Character(a, "Rain", "رين", "female", status="suggested"))
    store.add(conn, Term(a, "Aspect", "الجانب", "term", case_sensitive=True))
    store.add(conn, Term(a, "Dream Realm", "عالم الأحلام", "place", notes="سطر\nثانٍ"))
    store.add(conn, Phrase(None, "shrugged", "هزّ كتفيه", variants=("shrug", "shrugs", "shrugging")))
    store.add(conn, Phrase(a, "cleared his throat", "تنحنح"))
    store.add(conn, StyleRule(None, "ضع الحوار بين « »."))
    store.add(conn, StyleRule(None, "لا تترك كلمات إنجليزية."))

    cases = [
        ("characters", a),
        ("glossary", a),
        ("phrasebook", None),
        ("phrasebook", a),
        ("style", None),
    ]
    for kind, scope in cases:
        path = tmp_path / f"{kind}-{scope}.csv"
        n = export_csv(conn, kind, scope, path)
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")  # BOM for Excel
        assert n == len(store.list_entries(conn, kind, scope)) > 0
        target = db.create_project(conn, f"copy of {kind} {scope}").id
        result = import_csv(conn, kind, target, path)
        assert (result.added, result.updated) == (n, 0)
        original = store.list_entries(conn, kind, scope)
        copied = store.list_entries(conn, kind, target)
        if kind == "style":
            assert [r.rule_ar for r in copied] == [r.rule_ar for r in original]
        else:
            assert _keyfields(copied) == _keyfields(original)

    # importing the same file again updates instead of duplicating
    path = tmp_path / "characters-again.csv"
    export_csv(conn, "characters", a, path)
    assert import_csv(conn, "characters", b, path).added == 2
    assert import_csv(conn, "characters", b, path).updated == 2
    assert len(store.list_entries(conn, "characters", b)) == 2


def test_spreadsheet_edits_update_by_key(conn, tmp_path):
    a = db.create_project(conn, "A").id
    store.add(conn, Term(a, "Aspect", "الجانب"))
    path = tmp_path / "g.csv"
    path.write_text(
        "term_en,term_ar,category,case_sensitive\n"
        "aspect,السِّمة,term,YES\n"  # different case: updates the existing entry
        "Nightmare Spell,تعويذة الكابوس,,\n",  # empty optional cells -> defaults
        encoding="utf-8",  # no BOM is fine too
    )
    result = import_csv(conn, "glossary", a, path)
    assert (result.added, result.updated) == (1, 1)
    terms = {t.term_en: t for t in store.list_entries(conn, "glossary", a)}
    # matched case-insensitively; the spreadsheet's spelling is kept
    assert terms["aspect"].term_ar == "السِّمة" and terms["aspect"].case_sensitive
    assert (
        terms["Nightmare Spell"].category == "other"
        and terms["Nightmare Spell"].status == "approved"
    )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("term_ar\nx\n", "missing column"),
        ("term_en,term_ar,colour\nA,ب,red\n", "unknown column"),
        ("term_en,term_ar,category\nA,ب,weapon\n", "line 2"),
        ("term_en,term_ar,case_sensitive\nA,ب,maybe\n", "line 2"),
        ("term_en,term_ar\nA,ب\na,ج\n", "duplicate"),
        ("term_en,term_ar\nA,\n", "line 2"),
    ],
)
def test_invalid_files_change_nothing(conn, tmp_path, content, message):
    a = db.create_project(conn, "A").id
    store.add(conn, Term(a, "Existing", "موجود"))
    path = tmp_path / "bad.csv"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CsvImportError, match=message):
        import_csv(conn, "glossary", a, path)
    assert [t.term_en for t in store.list_entries(conn, "glossary", a)] == ["Existing"]


def test_bad_alias_syntax(conn, tmp_path):
    a = db.create_project(conn, "A").id
    path = tmp_path / "c.csv"
    path.write_text("name_en,name_ar,aliases\nSunny,صني,Sunless صنلس\n", encoding="utf-8")
    with pytest.raises(CsvImportError, match="English=Arabic"):
        import_csv(conn, "characters", a, path)


def test_characters_need_a_project(conn, tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("name_en,name_ar\nSunny,صني\n", encoding="utf-8")
    with pytest.raises(CsvImportError, match="project"):
        import_csv(conn, "characters", None, path)


def test_phrasebook_seed_format_and_legacy_headers(conn, tmp_path):
    a = db.create_project(conn, "A").id
    seed = tmp_path / "phrasebook.csv"
    seed.write_text(
        "term_en,variants,term_ar,notes\n"
        "shrugged,shrug|shrugs|shrugged|shrugging,هزّ كتفيه,male subject; female: هزّت كتفيها\n"
        "nodded,nod|nods,أومأ برأسه,adapt gender to subject\n",
        encoding="utf-8",
    )
    assert import_csv(conn, "phrasebook", None, seed).added == 2
    p = store.find_by_key(conn, "phrasebook", None, "shrugged")
    assert p.variants == ("shrug", "shrugs", "shrugging")  # duplicate of the key dropped
    assert p.notes == "male subject; female: هزّت كتفيها"
    out = tmp_path / "out.csv"
    export_csv(conn, "phrasebook", None, out)
    assert out.read_text(encoding="utf-8-sig").splitlines()[0] == "term_en,variants,term_ar,notes"
    legacy = tmp_path / "legacy.csv"
    legacy.write_text("phrase_en,phrase_ar,variants\nsighed,تنهّد,sigh | sighs\n", encoding="utf-8")
    assert import_csv(conn, "phrasebook", a, legacy).added == 1


def test_glossary_aliases_round_trip_and_cli(conn, tmp_path, capsys):
    from engine import cli

    a = db.create_project(conn, "A").id
    store.add(conn, Term(a, "Nightmare", "كابوس", aliases=("كوابيس", " كوابيس", "كابوس")))
    t = store.find_by_key(conn, "glossary", a, "Nightmare")
    assert t.aliases == ("كوابيس",)  # stripped, de-duplicated, primary form removed
    path = tmp_path / "g.csv"
    export_csv(conn, "glossary", a, path)
    text = path.read_text(encoding="utf-8-sig")
    assert text.splitlines()[0].startswith("term_en,term_ar,aliases,")
    assert "Nightmare,كابوس,كوابيس," in text
    b = db.create_project(conn, "B").id
    import_csv(conn, "glossary", b, path)
    assert store.find_by_key(conn, "glossary", b, "nightmare").aliases == ("كوابيس",)

    dbp = conn.execute("PRAGMA database_list").fetchone()[2]
    assert cli.main(["--db", dbp, "glossary", "add", "-p", str(a), "--en", "Awakened",
                     "--ar", "المستيقظ", "--alias", "المستيقظون"]) == 0  # fmt: skip
    assert "also: المستيقظون" in capsys.readouterr().out
