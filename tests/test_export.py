import csv
import io
import json
import sqlite3
import zipfile

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.generate.export import (
    ExportFormat,
    TableRequest,
    export,
    generate_dataset,
    order_by_dependencies,
    sql_literal,
)
from datafaker.generate.generator import GenerationError


@pytest.fixture
def ro_engine(sqlite_db):
    return make_engine(build_sqlite_url(sqlite_db, read_only=True))


def snapshot(path):
    return path.read_bytes()


def test_dependency_order(ro_engine):
    assert order_by_dependencies(ro_engine, ["readings", "machines"]) == ["machines", "readings"]


def test_dataset_fk_points_into_the_dataset(ro_engine):
    machines, readings = generate_dataset(
        ro_engine, [TableRequest("readings", 50), TableRequest("machines", 5)], seed=1
    )
    ids = {r["id"] for r in machines.rows}
    assert ids == {1, 2, 3, 4, 5}  # auto-increment keys are generated for export
    assert {r["machine_id"] for r in readings.rows} <= ids


def test_child_alone_from_empty_db_is_explained(ro_engine):
    with pytest.raises(GenerationError, match="Fill that table first"):
        generate_dataset(ro_engine, [TableRequest("readings", 5)])


@pytest.mark.parametrize("fmt", list(ExportFormat))
def test_export_never_writes(sqlite_db, ro_engine, fmt):
    before = snapshot(sqlite_db)
    file = export(
        ro_engine, [TableRequest("machines", 3), TableRequest("readings", 10)], fmt, seed=2
    )
    assert file.content
    assert snapshot(sqlite_db) == before


def test_csv_zip_and_single_csv(ro_engine):
    file = export(ro_engine, [TableRequest("machines", 3), TableRequest("readings", 4)], "csv")
    assert file.filename == "dataset.zip"
    with zipfile.ZipFile(io.BytesIO(file.content)) as zf:
        assert sorted(zf.namelist()) == ["machines.csv", "readings.csv"]
        rows = list(csv.DictReader(io.StringIO(zf.read("readings.csv").decode())))
    assert len(rows) == 4 and set(rows[0]) == {"id", "machine_id", "temperature", "rpm"}

    single = export(ro_engine, [TableRequest("machines", 2)], ExportFormat.CSV)
    assert single.filename == "machines.csv" and single.content.count(b"\n") == 3


def test_json(ro_engine):
    data = json.loads(export(ro_engine, [TableRequest("machines", 3)], "json").content)
    assert list(data) == ["machines"] and len(data["machines"]) == 3


def test_sql_script_runs_on_a_copy(sqlite_db, ro_engine, tmp_path):
    script = export(
        ro_engine, [TableRequest("machines", 4), TableRequest("readings", 20)], "sql"
    ).content.decode()
    copy = tmp_path / "copy.db"
    copy.write_bytes(sqlite_db.read_bytes())
    con = sqlite3.connect(copy)
    con.executescript(script)
    assert con.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 20
    con.close()


def test_sqlite_file_has_schema_and_rows(ro_engine, tmp_path):
    file = export(ro_engine, [TableRequest("machines", 4), TableRequest("readings", 9)], "sqlite")
    out = tmp_path / "out.sqlite"
    out.write_bytes(file.content)
    con = sqlite3.connect(out)
    assert con.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 9
    assert con.execute("PRAGMA foreign_key_list(readings)").fetchall()
    con.close()


def test_read_only_sqlite_refuses_writes(ro_engine):
    with pytest.raises(OperationalError, match="readonly"), ro_engine.begin() as db:
        db.execute(text("INSERT INTO machines (name) VALUES ('x')"))


def test_sql_literal_escaping():
    from sqlalchemy.dialects import mysql, postgresql

    pg, my = postgresql.dialect(), mysql.dialect()
    assert sql_literal("O'Brien", pg) == "'O''Brien'"
    assert sql_literal("a\\b", my) == "'a\\\\b'"
    assert sql_literal(None, pg) == "NULL"
    assert sql_literal(True, pg) == "TRUE"
    assert sql_literal(b"\x01", pg) == "'\\x01'"
    assert sql_literal({"a": 1}, pg) == "'{\"a\": 1}'"
