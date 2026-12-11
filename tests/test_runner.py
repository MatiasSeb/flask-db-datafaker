import sqlite3

import pytest

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table
from datafaker.generate.generator import GenerationError
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import build_generator, insert_rows


def fill(engine, table, rows, seed=1):
    info = describe_table(engine, table)
    plans = [suggest(c) for c in info.columns]
    gen = build_generator(engine, info, plans, seed=seed, locale="es_CL")
    return insert_rows(engine, info, gen, rows, batch_size=37)


def count(path, table):
    con = sqlite3.connect(path)
    try:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
    finally:
        con.close()


def test_fill_parent_then_child_respects_fk_and_unique(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    assert fill(engine, "machines", 120).inserted == 120
    assert fill(engine, "readings", 500).inserted == 500

    con = sqlite3.connect(sqlite_db)
    orphans = con.execute(
        "SELECT COUNT(*) FROM readings r LEFT JOIN machines m ON m.id = r.machine_id "
        "WHERE m.id IS NULL"
    ).fetchone()[0]
    names = con.execute("SELECT COUNT(DISTINCT name), COUNT(*) FROM machines").fetchone()
    con.close()
    assert orphans == 0
    assert names[0] == names[1] == 120


def test_second_run_keeps_unique_columns_unique(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    fill(engine, "machines", 50, seed=7)
    fill(engine, "machines", 50, seed=7)  # same seed would repeat names without the DB check
    assert count(sqlite_db, "machines") == 100


def test_child_before_parent_is_explained(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    with pytest.raises(GenerationError, match="machines"):
        fill(engine, "readings", 10)


def test_failed_insert_rolls_back(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info = describe_table(engine, "machines")
    plans = [suggest(c) for c in info.columns]
    plans[1].strategy = "null"  # name is NOT NULL: the database refuses
    gen = build_generator(engine, info, plans, seed=1, locale="en_US")
    with pytest.raises(Exception, match="NOT NULL"):
        insert_rows(engine, info, gen, 10)
    assert count(sqlite_db, "machines") == 0
