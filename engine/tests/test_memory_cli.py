import pytest

from engine import cli, db
from engine.memory import store


@pytest.fixture
def dbp(tmp_path):
    path = str(tmp_path / "m.db")
    conn = db.connect(path)
    db.create_project(conn, "Shadow Slave")
    db.create_project(conn, "Other")
    conn.close()
    return path


def run(dbp, *argv):
    return cli.main(["--db", dbp, *argv])


def test_crud_for_every_kind(dbp, capsys):
    assert run(dbp, "characters", "add", "-p", "1", "--en", "Sunny", "--ar", "صني",
               "--gender", "male", "--alias", "Sunless=صنلس",
               "--alias", "the old policeman=الشرطي العجوز") == 0  # fmt: skip
    assert run(dbp, "glossary", "add", "-p", "1", "--en", "Aspect", "--ar", "الجانب",
               "--category", "term", "--case-sensitive") == 0  # fmt: skip
    assert run(dbp, "phrasebook", "add", "--global", "--en", "shrugged", "--ar", "هزّ كتفيه",
               "--variant", "shrug", "--variant", "shrugs") == 0  # fmt: skip
    assert run(dbp, "phrasebook", "add", "-p", "1", "--en", "shrugged", "--ar", "رفع كتفيه") == 0
    assert run(dbp, "style", "add", "--global", "--rule", "ضع الحوار بين « ».") == 0
    capsys.readouterr()

    assert run(dbp, "characters", "list", "-p", "1") == 0
    out = capsys.readouterr().out
    assert "Sunny → صني\tmale\taliases: Sunless=صنلس, the old policeman=الشرطي العجوز" in out
    assert run(dbp, "characters", "list", "-p", "2") == 0  # isolation
    assert capsys.readouterr().out == ""

    assert run(dbp, "phrasebook", "list", "-p", "1", "--effective") == 0
    assert "رفع كتفيه" in (out := capsys.readouterr().out) and "هزّ كتفيه" not in out
    assert run(dbp, "phrasebook", "list", "-p", "2", "--effective") == 0
    assert "هزّ كتفيه" in capsys.readouterr().out

    assert run(dbp, "glossary", "edit", "1", "--ar", "السِّمة", "--no-case-sensitive") == 0
    conn = db.connect(dbp)
    term = store.get(conn, "glossary", 1)
    assert (term.term_ar, term.case_sensitive) == ("السِّمة", False)
    assert run(dbp, "glossary", "delete", "1") == 0
    assert store.get(conn, "glossary", 1) is None
    conn.close()


def test_scope_errors(dbp, capsys):
    assert run(dbp, "characters", "add", "--en", "X", "--ar", "س") == 1
    assert "--project" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # characters have no --global flag at all
        run(dbp, "characters", "list", "--global")
    assert run(dbp, "phrasebook", "list") == 1
    assert "--global" in capsys.readouterr().err
    assert run(dbp, "phrasebook", "list", "-p", "1", "--global") == 1
    assert run(dbp, "glossary", "list", "-p", "99") == 1
    assert run(dbp, "glossary", "edit", "42", "--ar", "س") == 1
    assert run(dbp, "glossary", "add", "-p", "1", "--en", "A") == 1  # missing --ar
    assert "term_ar" in capsys.readouterr().err


def test_csv_export_import_via_cli(dbp, tmp_path, capsys):
    run(dbp, "characters", "add", "-p", "1", "--en", "Sunny", "--ar", "صني", "--gender", "male")
    path = tmp_path / "chars.csv"
    assert run(dbp, "characters", "export", "-p", "1", str(path)) == 0
    text = path.read_text(encoding="utf-8-sig")
    assert text.splitlines()[0] == "name_en,name_ar,gender,aliases,description,status,notes"
    path.write_text(text + "Rain,رين,female,,أخت صني الصغرى,approved,\n", encoding="utf-8-sig")
    assert run(dbp, "characters", "import", "-p", "2", str(path)) == 0
    assert "2 added, 0 updated" in capsys.readouterr().out
    conn = db.connect(dbp)
    assert [c.name_en for c in store.list_entries(conn, "characters", 2)] == ["Sunny", "Rain"]
    assert [c.name_en for c in store.list_entries(conn, "characters", 1)] == ["Sunny"]
    conn.close()

    bad = tmp_path / "bad.csv"
    bad.write_text("name_en,name_ar,gender\nX,س,robot\n", encoding="utf-8")
    assert run(dbp, "characters", "import", "-p", "1", str(bad)) == 1
    assert "nothing changed" in capsys.readouterr().err
    assert run(dbp, "characters", "import", "-p", "1", str(tmp_path / "nope.csv")) == 1
