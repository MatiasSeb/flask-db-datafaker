import csv
import datetime as dt
import io
import json
import sqlite3
import tomllib

import pytest
from sqlalchemy import make_url

from datafaker.__main__ import main
from datafaker.db.engines import make_engine
from datafaker.db.introspect import Category, ColumnInfo, TableInfo, constrained_columns
from datafaker.generate.export import ExportFormat, TableRequest, export
from datafaker.generate.generator import GenerationError, RowGenerator
from datafaker.generate.heuristics import ColumnPlan
from datafaker.generate.planfile import PlanFileError, dump_plans, loads_plan
from datafaker.generate.quality import (
    IssueRates,
    QualityError,
    QualitySettings,
    Target,
    int_limits,
    parse_quality,
)
from datafaker.generate.runner import build_generator, insert_rows


def col(name, category, *, nullable=True, unique=False, pk=False, fk=None, type_=None, **kw):
    return ColumnInfo(
        name=name,
        type=type_ or category.value.upper(),
        nullable=nullable,
        default=None,
        primary_key=pk,
        autoincrement=False,
        unique=unique or pk,
        foreign_key=fk,
        category=category,
        **kw,
    )


ID = ColumnPlan(
    col("id", Category.INTEGER, nullable=False, pk=True), "sequence", {"start": 1, "step": 1}
)
TEMP = ColumnPlan(
    col("temperature", Category.FLOAT, nullable=False),
    "float_range",
    {"min": 20, "max": 30, "decimals": 2},
)
CODE = ColumnPlan(col("code", Category.STRING, length=12), "pattern", {"pattern": "AB-####"})
TAKEN = ColumnPlan(col("taken_at", Category.DATETIME), "recent", {"days": 7})
PLANS = [ID, TEMP, CODE, TAKEN]
NOW = dt.datetime(2026, 12, 16, 12, 0)


def gen(quality=None, target=Target.DATABASE, plans=PLANS, **kw):
    return RowGenerator(plans, seed=7, now=NOW, quality=quality, target=target, **kw)


def everything(pct, dup=0):
    return QualitySettings(duplicate_pct=dup, rates=IssueRates(pct, pct, pct))


def test_no_settings_change_nothing():
    clean = gen().rows(200)
    assert gen(QualitySettings()).rows(200) == clean
    assert gen(QualitySettings()).quality is None


def test_problems_come_on_top_of_the_same_clean_data():
    clean = gen().rows(300)
    dirty_gen = gen(everything(5))
    dirty = dirty_gen.rows(300)
    changed = sum(a[k] != b[k] for a, b in zip(clean, dirty, strict=True) for k in a)
    assert 0 < changed <= sum(dirty_gen.quality.counts.values())
    assert [r["id"] for r in dirty] == [r["id"] for r in clean]  # the key is left alone


def test_database_target_respects_not_null_and_types():
    g = gen(everything(30))
    rows = g.rows(400)
    assert all(r["temperature"] is not None for r in rows)  # NOT NULL
    assert all(isinstance(r["temperature"], float) for r in rows)  # no text in a FLOAT
    assert all(isinstance(r["taken_at"], dt.datetime | type(None)) for r in rows)
    assert any(r["temperature"] > 30 or r["temperature"] < 20 for r in rows)
    assert any(r["taken_at"] and r["taken_at"] > NOW for r in rows)  # from the future
    assert any(r["code"] is None for r in rows)
    assert all(r["code"] is None or len(r["code"]) <= 12 for r in rows)
    notes = " | ".join(g.quality.skipped)
    assert "nulls not added to temperature (NOT NULL)" in notes
    assert "invalid formats not added to temperature (FLOAT column)" in notes


def test_file_target_takes_everything():
    g = gen(everything(30), target=Target.FILE)
    rows = g.rows(400)
    assert any(r["temperature"] is None for r in rows)
    assert any(isinstance(r["temperature"], str) for r in rows)
    assert any(isinstance(r["taken_at"], str) for r in rows)
    assert any(r["taken_at"] == dt.datetime(1970, 1, 1) for r in rows)
    assert g.quality.skipped == []


def test_duplicates_keep_keys_fresh_in_a_database():
    g = gen(QualitySettings(duplicate_pct=20))
    rows = g.rows(300)
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids)
    body = [tuple(v for k, v in r.items() if k != "id") for r in rows]
    assert len(set(body)) < len(body)
    assert 30 < g.quality.counts["duplicate_pct"] < 90


def test_duplicates_are_exact_in_files():
    rows = gen(QualitySettings(duplicate_pct=20), target=Target.FILE).rows(300)
    ids = [r["id"] for r in rows]
    assert len(set(ids)) < len(ids)


def test_duplicates_need_something_besides_keys():
    g = gen(QualitySettings(duplicate_pct=50), plans=[ID])
    assert g.quality is not None and not g.quality.active
    assert "every generated column is a key" in g.quality.skipped[0]


def test_column_settings_win_and_reach_the_primary_key_in_files():
    settings = QualitySettings(
        rates=IssueRates(null_pct=0),
        columns={"id": IssueRates(null_pct=50), "code": IssueRates(invalid_pct=100)},
    )
    rows = gen(settings, target=Target.FILE).rows(100)
    assert any(r["id"] is None for r in rows)
    clean = gen().rows(100)
    assert all(a["code"] != b["code"] for a, b in zip(rows, clean, strict=True))


def test_explicit_settings_that_cannot_apply_are_reported():
    settings = QualitySettings(columns={"id": IssueRates(null_pct=5)})
    g = gen(settings)
    assert g.quality.skipped == ["nulls not added to id (NOT NULL)"]


def test_unknown_column_is_an_error():
    with pytest.raises(GenerationError, match="unknown columns: nope"):
        gen(QualitySettings(columns={"nope": IssueRates(null_pct=1)}))


def test_out_of_range_integers_fit_the_column():
    small = ColumnPlan(
        col("level", Category.INTEGER, type_="SMALLINT"), "int_range", {"min": 0, "max": 30000}
    )
    rows = gen(QualitySettings(rates=IssueRates(out_of_range_pct=100)), plans=[small]).rows(200)
    assert all(-32768 <= r["level"] <= 32767 for r in rows)
    assert int_limits(col("x", Category.INTEGER, type_="TINYINT")) == (0, 127)
    assert int_limits(col("x", Category.INTEGER, type_="INTEGER UNSIGNED")) == (0, 2**32 - 1)
    assert int_limits(col("x", Category.INTEGER, type_="NUMBER(3)", precision=3)) == (-999, 999)


def test_orphan_references_in_files():
    fk = ColumnPlan(col("machine_id", Category.INTEGER, fk="machines.id"), "foreign_key", {})
    g = gen(
        QualitySettings(columns={"machine_id": IssueRates(out_of_range_pct=100)}),
        target=Target.FILE,
        plans=[fk],
        fk_values={"machine_id": [1, 2, 3]},
    )
    assert all(r["machine_id"] > 3 for r in g.rows(50))


def test_parse_quality_errors():
    with pytest.raises(QualityError, match="between 0 and 100"):
        parse_quality({"null_pct": 101}, "q")
    with pytest.raises(QualityError, match="unexpected spike_pct"):
        parse_quality({"columns": {"a": {"spike_pct": 1}}}, "q")
    with pytest.raises(QualityError, match="must be a number"):
        parse_quality({"null_pct": "5"}, "q")


def test_plan_file_round_trip():
    text = """
[tables.readings.quality]
duplicate_pct = 1.5
null_pct = 2

[tables.readings.quality.columns.temperature]
out_of_range_pct = 5
"""
    plan = loads_plan(text.encode())
    q = plan.tables["readings"].quality
    assert q.duplicate_pct == 1.5 and q.rates.null_pct == 2
    assert q.columns["temperature"].out_of_range_pct == 5
    info = TableInfo("readings", [p.column for p in PLANS], ("id",))
    dumped = dump_plans([(info, PLANS, 10)], quality={"readings": q})
    data = tomllib.loads(dumped)
    assert data["tables"]["readings"]["quality"] == {
        "duplicate_pct": 1.5,
        "null_pct": 2,
        "columns": {"temperature": {"out_of_range_pct": 5}},
    }
    assert "# [tables.readings.quality]" in dump_plans([(info, PLANS, 10)])
    with pytest.raises(PlanFileError, match="unexpected bogus"):
        loads_plan(b"[tables.readings.quality]\nbogus = 1\n")


@pytest.fixture
def quality_db(tmp_path):
    path = tmp_path / "q.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE machines (id INTEGER PRIMARY KEY, name VARCHAR(40) NOT NULL UNIQUE);
        CREATE TABLE readings (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machines(id),
            temperature REAL CHECK (temperature < 500),
            shift VARCHAR(10),
            line INTEGER,
            email VARCHAR(60),
            taken_at DATETIME NOT NULL,
            UNIQUE (email, line)
        );
        INSERT INTO machines (name) VALUES ('a'), ('b'), ('c');
        """
    )
    con.close()
    return path


def test_constrained_columns(quality_db):
    engine = make_engine(make_url(f"sqlite:///{quality_db}"))
    from datafaker.db.introspect import describe_table

    checked, composite = constrained_columns(engine, describe_table(engine, "readings"))
    assert checked == {"temperature"}
    assert composite == {"email", "line"}


def test_fill_command_inserts_dirty_rows(quality_db, capsys):
    url = f"sqlite:///{quality_db}"
    args = ["fill", "readings", "-n", "400", "--seed", "3", "--url", url]
    dirty = ["--inject-nulls", "5", "--inject-duplicates", "3", "--inject-out-of-range", "3"]
    assert main([*args, *dirty, "--inject-invalid", "3"]) == 0
    out = capsys.readouterr().out
    assert "Inserted 400 rows into readings." in out
    assert "Data quality issues:" in out and "duplicate rows" in out
    assert "nulls not added to machine_id, taken_at (NOT NULL)" in out
    assert "CSV, JSON and Parquet exports take them" in out
    con = sqlite3.connect(quality_db)
    nulls = con.execute("SELECT COUNT(*) FROM readings WHERE email IS NULL").fetchone()[0]
    assert nulls > 0


def test_export_command_takes_every_problem(quality_db, tmp_path, capsys):
    out_file = tmp_path / "r.csv"
    url = f"sqlite:///{quality_db}"
    assert (
        main(
            ["export", "readings", "-n", "300", "--seed", "1", "--url", url, "-o", str(out_file)]
            + ["--inject-nulls", "5", "--inject-invalid", "5", "--inject-duplicates", "5"]
        )
        == 0
    )
    assert "readings: added" in capsys.readouterr().out
    rows = list(csv.DictReader(io.StringIO(out_file.read_text())))
    assert any(r["machine_id"] == "" for r in rows)  # NULL in a NOT NULL column
    assert len({r["id"] for r in rows}) < len(rows)  # exact duplicates


def test_export_to_sqlite_keeps_constraints(quality_db):
    engine = make_engine(make_url(f"sqlite:///{quality_db}"), read_only=True)
    file = export(
        engine,
        [TableRequest("readings", 200, quality=everything(20, dup=10))],
        ExportFormat.SQLITE,
        seed=1,
    )
    assert file.content.startswith(b"SQLite format 3")
    assert any("not added to machine_id" in n for n in file.notes)


def test_bad_cli_percent(quality_db, capsys):
    with pytest.raises(SystemExit):
        main(["fill", "readings", "--url", f"sqlite:///{quality_db}", "--inject-nulls", "150"])
    assert "between 0 and 100" in capsys.readouterr().err


def test_stream_keeps_duplicates_across_ticks(quality_db):
    engine = make_engine(make_url(f"sqlite:///{quality_db}"))
    from datafaker.db.introspect import describe_table
    from datafaker.generate.heuristics import suggest

    info = describe_table(engine, "readings")
    g = build_generator(
        engine,
        info,
        [suggest(c) for c in info.columns],
        seed=1,
        locale="en_US",
        quality=QualitySettings(duplicate_pct=50),
    )
    for _ in range(5):
        insert_rows(engine, info, g, 2)
    assert g.quality.counts["duplicate_pct"] > 0


def test_web_preview_and_plan_download(client, quality_db):
    client.post("/connect/sqlite", data={"path": str(quality_db)})
    res = client.post(
        "/tables/readings",
        data={"rows": "50", "locale": "en_US", "preview": "1", "null_pct": "10", "fmt": "csv"},
    )
    assert res.status_code == 200
    assert b"Data quality: added" in res.data
    res = client.post(
        "/tables/readings",
        data={
            "rows": "50",
            "locale": "en_US",
            "download_plan": "1",
            "duplicate_pct": "2",
            "fmt": "csv",
            "quality_columns": json.dumps({"email": {"invalid_pct": 4}}),
        },
    )
    plan = tomllib.loads(res.data.decode())
    assert plan["tables"]["readings"]["quality"] == {
        "duplicate_pct": 2,
        "columns": {"email": {"invalid_pct": 4}},
    }


def test_web_export_page(client, quality_db):
    client.post("/connect/sqlite", data={"path": str(quality_db)})
    res = client.post(
        "/export",
        data={
            "table": "readings",
            "rows-readings": "100",
            "fmt": "json",
            "locale": "en_US",
            "null_pct": "20",
        },
    )
    assert res.status_code == 200
    data = json.loads(res.data)
    assert any(r["machine_id"] is None for r in data["readings"])
