import sqlite3

import pytest
from sqlalchemy import make_url

from datafaker.__main__ import main
from datafaker.db.engines import make_engine
from datafaker.db.introspect import composite_unique_keys, describe_table
from datafaker.generate.generator import GenerationError
from datafaker.generate.heuristics import ColumnPlan, suggest
from datafaker.generate.runner import build_generator, insert_rows


@pytest.fixture
def shifts_db(tmp_path):
    path = tmp_path / "s.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE output (
            id INTEGER PRIMARY KEY,
            shift VARCHAR(10) NOT NULL,
            line INTEGER NOT NULL,
            pieces INTEGER,
            UNIQUE (shift, line)
        );
        CREATE TABLE pairs (a INTEGER NOT NULL, b INTEGER NOT NULL, PRIMARY KEY (a, b));
        CREATE UNIQUE INDEX ix_output_pieces ON output (pieces, line);
        INSERT INTO output (shift, line, pieces) VALUES ('A', 1, 5);
        """
    )
    con.close()
    return path


def engine_for(path):
    return make_engine(make_url(f"sqlite:///{path}"))


def plans(info, **overrides):
    out = []
    for col in info.columns:
        plan = suggest(col)
        if col.name in overrides:
            strategy, params = overrides[col.name]
            plan = ColumnPlan(col, strategy, params)
        out.append(plan)
    return out


def test_composite_keys_are_read(shifts_db):
    engine = engine_for(shifts_db)
    keys = composite_unique_keys(engine, describe_table(engine, "output"))
    assert ("shift", "line") in keys and ("pieces", "line") in keys
    assert composite_unique_keys(engine, describe_table(engine, "pairs")) == [("a", "b")]


def test_combinations_never_repeat(shifts_db):
    engine = engine_for(shifts_db)
    info = describe_table(engine, "output")
    gen = build_generator(
        engine,
        info,
        plans(
            info,
            shift=("choice", {"values": "A,B,C"}),
            line=("int_range", {"min": 1, "max": 20}),
        ),
        seed=1,
        locale="en_US",
    )
    insert_rows(engine, info, gen, 50)  # 60 combinations, one already used
    con = sqlite3.connect(shifts_db)
    rows = con.execute("SELECT shift, line FROM output").fetchall()
    assert len(rows) == 51 and len(set(rows)) == 51


def test_too_few_combinations_is_a_clear_error(shifts_db):
    engine = engine_for(shifts_db)
    info = describe_table(engine, "output")
    gen = build_generator(
        engine,
        info,
        plans(
            info,
            shift=("choice", {"values": "A,B"}),
            line=("int_range", {"min": 1, "max": 2}),
        ),
        seed=1,
        locale="en_US",
    )
    with pytest.raises(GenerationError, match="new combination of shift, line"):
        gen.rows(10)


def test_composite_primary_key_with_the_cli(shifts_db, capsys):
    assert (
        main(["fill", "pairs", "-n", "300", "--seed", "2", "--url", f"sqlite:///{shifts_db}"]) == 0
    )
    assert "Inserted 300 rows into pairs." in capsys.readouterr().out
