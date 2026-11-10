from engine import cli, db
from engine.memory import store


def test_seed_style_rules_and_phrasebook(tmp_path, capsys):
    dbp = str(tmp_path / "s.db")
    # bundled seeds: style rules present, phrasebook not provided yet (or provided)
    assert cli.main(["--db", dbp, "seed"]) == 0
    conn = db.connect(dbp)
    rules = [r.rule_ar for r in store.list_entries(conn, "style", None)]
    assert len(rules) == 4 and "« »" in rules[0] and "[ ]" in rules[1]
    bundled = {p.phrase_en: p for p in store.list_entries(conn, "phrasebook", None)}
    assert len(bundled) >= 20 and bundled["nodded"].notes == "adapt gender to subject"
    conn.close()

    # second run doesn't overwrite edited rules
    cli.main(["--db", dbp, "style", "edit", "1", "--rule", "قاعدتي"])
    capsys.readouterr()
    assert cli.main(["--db", dbp, "seed"]) == 0
    assert "already present, skipped" in capsys.readouterr().err
    conn = db.connect(dbp)
    assert store.list_entries(conn, "style", None)[0].rule_ar == "قاعدتي"
    conn.close()

    # custom dir with a phrasebook
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (seeds / "phrasebook.csv").write_text(
        "phrase_en,phrase_ar,variants,notes\n"
        "shrugged,هزّ كتفيه,shrug | shrugs | shrugging,\n"
        "cleared his throat,تنحنح,cleared her throat,\n",
        encoding="utf-8-sig",
    )
    assert cli.main(["--db", dbp, "seed", "--dir", str(seeds)]) == 0
    assert "phrasebook: " in capsys.readouterr().err  # bundled phrasebook present: skipped
    assert cli.main(["--db", dbp, "seed", "--dir", str(seeds), "--force"]) == 0
    out, err = capsys.readouterr()
    assert "phrasebook: 0 added, 2 updated" in out and "style_rules.csv not found" in err
    conn = db.connect(dbp)
    phrases = {p.phrase_en: p for p in store.list_entries(conn, "phrasebook", None)}
    assert phrases["shrugged"].variants == ("shrug", "shrugs", "shrugging")
    conn.close()

    (seeds / "phrasebook.csv").write_text("phrase_en,phrase_ar\nx,\n", encoding="utf-8")
    assert cli.main(["--db", dbp, "seed", "--dir", str(seeds), "--force"]) == 1
