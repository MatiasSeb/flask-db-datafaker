import sqlite3

import pytest

from datafaker.__main__ import main, resolve_url


def rows(path, table):
    con = sqlite3.connect(path)
    try:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
    finally:
        con.close()


def test_tables_lists_and_plans(sqlite_db, capsys):
    url = f"sqlite:///{sqlite_db}"
    assert main(["tables", "--url", url]) == 0
    assert capsys.readouterr().out.split() == ["machines", "readings"]
    assert main(["tables", "readings", "--url", url]) == 0
    out = capsys.readouterr().out
    assert "machine_id" in out and "foreign_key" in out and "walk" in out


def test_fill_uses_env_url(sqlite_db, monkeypatch, capsys):
    monkeypatch.setenv("DATAFAKER_URL", f"sqlite:///{sqlite_db}")
    assert main(["fill", "machines", "-n", "40", "--seed", "1", "--locale", "es_CL"]) == 0
    assert main(["fill", "readings", "-n", "250"]) == 0
    assert "Inserted 250 rows into readings." in capsys.readouterr().out
    assert rows(sqlite_db, "readings") == 250


def test_fill_child_first_is_a_clear_error(sqlite_db, capsys):
    assert main(["fill", "readings", "--url", f"sqlite:///{sqlite_db}"]) == 1
    assert "Fill that table first" in capsys.readouterr().err


def test_stream_with_ticks(sqlite_db, capsys):
    url = f"sqlite:///{sqlite_db}"
    main(["fill", "machines", "-n", "3", "--url", url])
    assert main(["stream", "readings", "-n", "5", "-i", "0.1", "--ticks", "3", "--url", url]) == 0
    assert "Inserted 15 rows in 3 ticks." in capsys.readouterr().out
    assert rows(sqlite_db, "readings") == 15


def test_missing_url_and_table(monkeypatch, capsys, sqlite_db):
    monkeypatch.delenv("DATAFAKER_URL", raising=False)
    assert main(["fill", "machines"]) == 1
    assert "DATAFAKER_URL" in capsys.readouterr().err
    assert main(["fill", "nope", "--url", f"sqlite:///{sqlite_db}"]) == 1
    assert "Table not found" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("raw", "driver"),
    [
        ("postgresql://u:p@h/db", "postgresql+psycopg"),
        ("mysql://u:p@h/db", "mysql+pymysql"),
        ("postgresql+psycopg2://u:p@h/db", "postgresql+psycopg2"),
        ("sqlite:///x.db", "sqlite"),
    ],
)
def test_default_drivers(raw, driver):
    assert resolve_url(raw).drivername == driver


def test_export_command(sqlite_db, tmp_path, capsys):
    before = sqlite_db.read_bytes()
    out = tmp_path / "data.zip"
    url = f"sqlite:///{sqlite_db}"
    assert main(["export", "--all", "-n", "7", "--url", url, "-o", str(out)]) == 0
    assert "Wrote 2 table(s), 7 rows each" in capsys.readouterr().out
    assert out.read_bytes().startswith(b"PK")
    assert sqlite_db.read_bytes() == before
    assert main(["export", "--url", url]) == 1


def test_sandbox_command(sqlite_db, tmp_path, capsys):
    before = sqlite_db.read_bytes()
    target = tmp_path / "sb.sqlite"
    url = f"sqlite:///{sqlite_db}"
    assert main(["sandbox", "--url", url, "--to", str(target), "-n", "12"]) == 0
    out = capsys.readouterr().out
    assert "Sandbox ready with 2 table(s), 12 rows each." in out
    assert rows(target, "readings") == 12
    assert sqlite_db.read_bytes() == before
    assert main(["sandbox", "--url", url, "--to", str(target)]) == 1
    assert "already exists" in capsys.readouterr().err
