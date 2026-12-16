import sqlite3

import pytest

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.generate.generator import GenerationError
from datafaker.generate.sandbox import create_sandbox, new_sqlite_url


@pytest.fixture
def source(sqlite_db):
    return make_engine(build_sqlite_url(sqlite_db, read_only=True))


def test_sandbox_copies_schema_and_fills_it(sqlite_db, source, tmp_path):
    before = sqlite_db.read_bytes()
    target = tmp_path / "sb.sqlite"
    result = create_sandbox(source, new_sqlite_url(target), rows=40, seed=1)
    assert result.tables == ["machines", "readings"]
    assert result.rows == {"machines": 40, "readings": 40}
    assert sqlite_db.read_bytes() == before

    con = sqlite3.connect(target)
    con.execute("PRAGMA foreign_keys = ON")
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    # keys still auto-increment in the copy
    con.execute("INSERT INTO machines (name) VALUES ('new one')")
    assert con.execute("SELECT max(id) FROM machines").fetchone()[0] == 41
    with pytest.raises(sqlite3.IntegrityError):  # unique constraint copied
        con.execute("INSERT INTO machines (name) VALUES ('new one')")
    con.close()


def test_sandbox_never_overwrites(source, tmp_path):
    existing = tmp_path / "taken.sqlite"
    existing.write_text("keep me")
    with pytest.raises(GenerationError, match="already exists"):
        new_sqlite_url(existing)
    assert existing.read_text() == "keep me"


def test_sandbox_refuses_non_empty_target(source, tmp_path):
    url = new_sqlite_url(tmp_path / "sb.sqlite")
    create_sandbox(source, url, rows=1)
    with pytest.raises(GenerationError, match="already has these tables"):
        create_sandbox(source, url, rows=1)


def test_sandbox_subset_and_empty(source, tmp_path):
    result = create_sandbox(
        source, new_sqlite_url(tmp_path / "sb.sqlite"), tables=["machines"], rows=0
    )
    assert result.rows == {"machines": 0}


@pytest.fixture
def rich_source(tmp_path):
    path = tmp_path / "rich.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE lines (
            id INTEGER PRIMARY KEY,
            plant VARCHAR(10) NOT NULL,
            code VARCHAR(10) NOT NULL,
            speed INTEGER CHECK (speed >= 0),
            label TEXT,
            CONSTRAINT ck_code CHECK (length(code) <= 10),
            UNIQUE (plant, code)
        );
        CREATE INDEX ix_lines_label ON lines (label);
        CREATE UNIQUE INDEX ux_lines_code_speed ON lines (code, speed);
        CREATE INDEX ix_lines_lower ON lines (lower(label));
        """
    )
    con.close()
    return make_engine(build_sqlite_url(path, read_only=True))


def _schema_sql(path):
    con = sqlite3.connect(path)
    try:
        return {
            name: sql
            for name, sql in con.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            )
        }
    finally:
        con.close()


def test_sandbox_copies_indexes_uniques_and_checks(rich_source, tmp_path):
    target = tmp_path / "sb.sqlite"
    result = create_sandbox(rich_source, new_sqlite_url(target), rows=0)
    schema = _schema_sql(target)
    assert "ix_lines_label" in schema
    assert schema["ux_lines_code_speed"].startswith("CREATE UNIQUE INDEX")
    assert "ix_lines_lower" not in schema
    table = schema["lines"]
    assert "UNIQUE (plant, code)" in table
    assert "speed >= 0" in table and "CONSTRAINT ck_code CHECK" in table
    assert any("ix_lines_lower" in note for note in result.skipped)

    con = sqlite3.connect(target)
    con.execute("INSERT INTO lines (plant, code, speed) VALUES ('a', 'x', 1)")
    with pytest.raises(sqlite3.IntegrityError):  # composite unique copied
        con.execute("INSERT INTO lines (plant, code, speed) VALUES ('a', 'x', 2)")
    with pytest.raises(sqlite3.IntegrityError):  # check copied
        con.execute("INSERT INTO lines (plant, code, speed) VALUES ('b', 'y', -1)")
    con.close()


def test_checks_only_travel_to_the_same_engine(rich_source):
    from datafaker.db.schema import portable_metadata

    copy = portable_metadata(rich_source, ["lines"], "postgresql")
    assert not any(
        c.__class__.__name__ == "CheckConstraint" for c in copy.metadata.tables["lines"].constraints
    )
    assert sum("CHECK" in note for note in copy.skipped) == 2
