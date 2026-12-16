"""Helpers shared by the integration tests that run against real database servers."""

import sqlite3

import pytest
from sqlalchemy import text

from datafaker.db.introspect import describe_table
from datafaker.generate.export import ExportFormat, TableRequest, export
from datafaker.generate.generator import GenerationError
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import build_generator, insert_rows
from datafaker.generate.sandbox import create_sandbox, new_sqlite_url


def fill(engine, table, n, seed=1, **fk_params):
    info = describe_table(engine, table)
    plans = [suggest(c) for c in info.columns]
    for plan in plans:
        if plan.strategy == "foreign_key":
            plan.params = {**plan.params, **fk_params}
    gen = build_generator(engine, info, plans, seed=seed, locale="es_CL")
    return insert_rows(engine, info, gen, n).inserted


def count(engine, table, where=""):
    with engine.connect() as db:
        return db.execute(text(f"SELECT count(*) FROM {table} {where}")).scalar()  # noqa: S608


def check_rows_per_parent(engine, parent, child):
    """``max_per_parent`` counts the child rows already in the table (GROUP BY on this engine)."""
    fill(engine, parent, 4)
    assert fill(engine, child, 8, max_per_parent=3) == 8
    assert fill(engine, child, 4, seed=2, max_per_parent=3) == 4
    with pytest.raises(GenerationError, match="max per parent"):
        fill(engine, child, 1, seed=3, max_per_parent=3)
    assert count(engine, child) == 12


def check_sqlite_export_and_sandbox(engine, names, tmp_path):
    file = export(engine, [TableRequest(n, 15) for n in names], ExportFormat.SQLITE, seed=2)
    out = tmp_path / "dataset.sqlite"
    out.write_bytes(file.content)
    con = sqlite3.connect(out)
    try:
        for name in names:
            assert con.execute(f"SELECT count(*) FROM {name}").fetchone()[0] == 15  # noqa: S608
        con.execute("PRAGMA foreign_keys = ON")
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        con.close()

    result = create_sandbox(
        engine, new_sqlite_url(tmp_path / "sb.sqlite"), tables=names, rows=25, seed=3
    )
    assert set(result.tables) == set(names)
    assert all(n == 25 for n in result.rows.values())
