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
