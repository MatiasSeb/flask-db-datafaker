import json
import sqlite3
import tomllib

import pytest

from datafaker.__main__ import main
from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table
from datafaker.generate.heuristics import suggest
from datafaker.generate.planfile import (
    PlanFileError,
    dump_plan,
    dump_plans,
    load_plan,
    parse_plan,
    plans_or_suggestions,
)


@pytest.fixture
def engine(sqlite_db):
    return make_engine(build_sqlite_url(sqlite_db))


@pytest.fixture
def readings(engine):
    return describe_table(engine, "readings")


def by_name(plans):
    return {p.column.name: p for p in plans}


def test_empty_plan_keeps_every_suggestion(readings):
    plans = parse_plan({}).plans_for(readings)
    expected = [suggest(c) for c in readings.columns]
    assert [(p.strategy, p.params) for p in plans] == [(p.strategy, p.params) for p in expected]
    assert plans_or_suggestions(None, readings)[2].strategy == "walk"


def test_override_one_column(readings):
    plan = parse_plan(
        {
            "seed": 7,
            "locale": "es_CL",
            "tables": {
                "readings": {
                    "rows": 30,
                    "columns": {
                        "temperature": {"strategy": "walk", "min": 40, "max": 85, "null_pct": 5}
                    },
                }
            },
        }
    )
    assert (plan.seed, plan.locale) == (7, "es_CL")
    assert plan.rows_for("readings", 100) == 30
    assert plan.rows_for("machines", 100) == 100
    temp = by_name(plan.plans_for(readings))["temperature"]
    assert temp.strategy == "walk"
    assert temp.params["min"] == 40.0 and temp.params["max"] == 85.0
    assert temp.params["step"] == 0.8  # same strategy: the rest keeps the suggestion
    assert temp.null_pct == 5


def test_other_strategy_takes_its_defaults(readings):
    plan = parse_plan(
        {
            "tables": {
                "readings": {"columns": {"temperature": {"strategy": "float_range", "max": 9}}}
            }
        }
    )
    temp = by_name(plan.plans_for(readings))["temperature"]
    assert temp.params == {"min": 0.0, "max": 9.0, "decimals": 2}


def test_same_strategy_keeps_suggested_params(readings):
    plan = parse_plan({"tables": {"readings": {"columns": {"rpm": {"max": 5000}}}}})
    rpm = by_name(plan.plans_for(readings))["rpm"]
    assert rpm.strategy == "walk"
    assert rpm.params["max"] == 5000.0
    assert rpm.params["step"] == suggest(rpm.column).params["step"]


def test_list_values_become_choices(engine):
    machines = describe_table(engine, "machines")
    plan = parse_plan(
        {
            "tables": {
                "machines": {"columns": {"name": {"strategy": "choice", "values": ["A", "B"]}}}
            }
        }
    )
    assert by_name(plan.plans_for(machines))["name"].params["values"] == "A,B"


@pytest.mark.parametrize(
    ("columns", "message"),
    [
        ({"nope": {"strategy": "null"}}, "has no column nope"),
        ({"rpm": {"strategy": "magic"}}, "unknown strategy 'magic'"),
        ({"rpm": {"strategy": "uuid"}}, "uuid does not fit"),
        ({"rpm": {"strategy": "walk", "maximum": 3}}, "no setting maximum"),
        ({"rpm": {"strategy": "walk", "min": 10, "max": 1}}, "Min must be lower"),
        ({"rpm": {"strategy": "int_range", "min": 1.5}}, "whole number"),
        ({"machine_id": {"null_pct": 10}}, "NOT NULL"),
        ({"rpm": {"null_pct": 150}}, "between 0 and 100"),
        ({"rpm": {"strategy": "walk", "step": True}}, "true or false"),
    ],
)
def test_mistakes_name_the_column(readings, columns, message):
    with pytest.raises(PlanFileError, match=message) as info:
        parse_plan({"tables": {"readings": {"columns": columns}}}).plans_for(readings)
    assert "readings" in str(info.value)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"rows": 3}, "unexpected rows"),
        ({"locale": "xx_XX"}, "unknown locale"),
        ({"seed": "abc"}, "seed must be"),
        ({"tables": {"readings": {"rows": -1}}}, "0 or more"),
        ({"tables": {"readings": {"colums": {}}}}, "unexpected colums"),
    ],
)
def test_file_level_mistakes(data, message):
    with pytest.raises(PlanFileError, match=message):
        parse_plan(data)


def test_dump_round_trips(engine, tmp_path):
    infos = [describe_table(engine, n) for n in ("machines", "readings")]
    text = dump_plan(infos)
    data = tomllib.loads(text)
    assert set(data["tables"]) == {"machines", "readings"}
    assert data["tables"]["readings"]["columns"]["temperature"]["strategy"] == "walk"
    path = tmp_path / "plan.toml"
    path.write_text(text, encoding="utf-8")
    plan = load_plan(path)
    for info in infos:
        got = [(p.strategy, p.params, p.null_pct) for p in plan.plans_for(info)]
        want = [(p.strategy, p.params, p.null_pct) for p in (suggest(c) for c in info.columns)]
        assert got == want


def test_dump_quotes_odd_names(tmp_path):
    con = sqlite3.connect(tmp_path / "odd.db")
    con.execute('CREATE TABLE "line items" ("unit.price" REAL, "año" INTEGER)')
    con.close()
    info = describe_table(make_engine(build_sqlite_url(tmp_path / "odd.db")), "line items")
    data = tomllib.loads(dump_plan([info], rows=5))
    table = data["tables"]["line items"]
    assert table["rows"] == 5
    assert set(table["columns"]) == {"unit.price", "año"}


def test_load_errors(tmp_path):
    with pytest.raises(PlanFileError, match="not found"):
        load_plan(tmp_path / "missing.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("[tables\n", encoding="utf-8")
    with pytest.raises(PlanFileError, match="not valid TOML"):
        load_plan(bad)


# -- command line --------------------------------------------------------------------------


PLAN = """
seed = 3

[tables.machines]
rows = 5

[tables.readings]
rows = 30

[tables.readings.columns.temperature]
strategy = "walk"
min = 40
max = 41
null_pct = 0
"""


@pytest.fixture
def plan_file(tmp_path):
    path = tmp_path / "plan.toml"
    path.write_text(PLAN, encoding="utf-8")
    return path


def query(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_plan_command_writes_and_keeps_files(sqlite_db, tmp_path, capsys):
    url = f"sqlite:///{sqlite_db}"
    out = tmp_path / "written.toml"
    assert main(["plan", "--url", url, "-o", str(out)]) == 0
    assert "Wrote the plan of 2 table(s)" in capsys.readouterr().out
    assert set(tomllib.loads(out.read_text(encoding="utf-8"))["tables"]) == {
        "machines",
        "readings",
    }
    assert main(["plan", "--url", url, "-o", str(out)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["plan", "readings", "--url", url]) == 0
    printed = tomllib.loads(capsys.readouterr().out)
    assert list(printed["tables"]) == ["readings"]


def test_fill_with_plan(sqlite_db, plan_file, capsys):
    url = f"sqlite:///{sqlite_db}"
    assert main(["fill", "machines", "--url", url, "--plan", str(plan_file)]) == 0
    assert main(["fill", "readings", "--url", url, "--plan", str(plan_file)]) == 0
    out = capsys.readouterr().out
    assert "Inserted 5 rows into machines." in out
    assert "Inserted 30 rows into readings." in out
    low, high = query(sqlite_db, "SELECT min(temperature), max(temperature) FROM readings")[0]
    assert 40 <= low <= high <= 41
    # an explicit -n wins over the plan's rows
    assert main(["fill", "machines", "-n", "2", "--url", url, "--plan", str(plan_file)]) == 0
    assert query(sqlite_db, "SELECT count(*) FROM machines")[0][0] == 7


def test_plan_seed_makes_runs_repeatable(sqlite_db, plan_file, tmp_path):
    url = f"sqlite:///{sqlite_db}"
    temperatures = []
    for name in ("a.json", "b.json"):
        out = tmp_path / name
        args = ["export", "--url", url, "--plan", str(plan_file), "-f", "json", "-o", str(out)]
        assert main(args) == 0
        data = json.loads(out.read_text(encoding="utf-8"))
        temperatures.append([r["temperature"] for r in data["readings"]])
    assert temperatures[0] == temperatures[1]
    assert len(temperatures[0]) == 30


def test_bad_plan_is_a_clear_error(sqlite_db, tmp_path, capsys):
    path = tmp_path / "bad.toml"
    path.write_text('[tables.readings.columns.rpm]\nstrategy = "uuid"\n', encoding="utf-8")
    url = f"sqlite:///{sqlite_db}"
    assert main(["fill", "readings", "--url", url, "--plan", str(path)]) == 1
    assert "readings.rpm: uuid does not fit" in capsys.readouterr().err


def test_export_uses_plan_tables_and_rows(sqlite_db, plan_file, tmp_path, capsys):
    url = f"sqlite:///{sqlite_db}"
    out = tmp_path / "data.sqlite"
    args = ["export", "--url", url, "--plan", str(plan_file), "-f", "sqlite", "-o", str(out)]
    assert main(args) == 0
    assert "Wrote 2 table(s), 35 rows in total" in capsys.readouterr().out
    assert query(out, "SELECT count(*) FROM machines")[0][0] == 5
    assert query(out, "SELECT count(*) FROM readings")[0][0] == 30
    low, high = query(out, "SELECT min(temperature), max(temperature) FROM readings")[0]
    assert 40 <= low <= high <= 41


def test_sandbox_with_plan(sqlite_db, plan_file, tmp_path, capsys):
    url = f"sqlite:///{sqlite_db}"
    target = tmp_path / "sb.sqlite"
    assert main(["sandbox", "--url", url, "--to", str(target), "--plan", str(plan_file)]) == 0
    assert "35 rows in total" in capsys.readouterr().out
    assert query(target, "SELECT count(*) FROM readings")[0][0] == 30
    other = tmp_path / "sb2.sqlite"
    args = ["sandbox", "--url", url, "--to", str(other), "--plan", str(plan_file), "-n", "4"]
    assert main(args) == 0
    assert "4 rows each" in capsys.readouterr().out


def test_sandbox_bad_plan_leaves_no_file(sqlite_db, tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text('[tables.readings.columns.nope]\nstrategy = "null"\n', encoding="utf-8")
    target = tmp_path / "sb.sqlite"
    args = ["sandbox", "--url", f"sqlite:///{sqlite_db}", "--to", str(target), "--plan", str(path)]
    assert main(args) == 1
    assert not target.exists()


def test_tables_shows_plan(sqlite_db, plan_file, capsys):
    path = plan_file.parent / "nulls.toml"
    path.write_text("[tables.readings.columns.temperature]\nnull_pct = 10\n", encoding="utf-8")
    assert main(["tables", "readings", "--url", f"sqlite:///{sqlite_db}", "--plan", str(path)]) == 0
    assert "10% NULL" in capsys.readouterr().out


def test_timezone_and_walk_group_by(readings):
    plan = parse_plan(
        {
            "timezone": "America/Santiago",
            "tables": {
                "readings": {
                    "columns": {"temperature": {"strategy": "walk", "group_by": "machine_id"}}
                }
            },
        }
    )
    assert plan.timezone == "America/Santiago"
    temp = by_name(plan.plans_for(readings))["temperature"]
    assert temp.params["group_by"] == "machine_id"
    assert temp.params["min"] == suggest(temp.column).params["min"]  # other settings kept
    with pytest.raises(PlanFileError, match="Unknown time zone"):
        parse_plan({"timezone": "Nowhere/Land"})


def test_cli_fill_with_group_by_and_timezone(sqlite_db, tmp_path, capsys):
    url = f"sqlite:///{sqlite_db}"
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'timezone = "UTC"\n'
        "[tables.readings.columns.temperature]\n"
        'strategy = "walk"\n'
        'group_by = "machine_id"\n'
    )
    assert main(["fill", "machines", "-n", "4", "--url", url]) == 0
    args = ["fill", "readings", "-n", "40", "--url", url, "--plan", str(plan)]
    assert main([*args, "--timezone", "America/Santiago"]) == 0
    assert main(["fill", "machines", "-n", "1", "--url", url, "--timezone", "Mars/Base"]) == 1
    assert "Unknown time zone" in capsys.readouterr().err


def test_industrial_profiles_round_trip_through_a_plan_file(readings):
    plan = parse_plan(
        {
            "tables": {
                "readings": {
                    "columns": {
                        "temperature": {"strategy": "cycle", "shape": "daylight", "noise": 2},
                        "rpm": {
                            "strategy": "state",
                            "values": "1:70,0:30",
                            "group_by": "machine_id",
                        },
                    }
                }
            }
        }
    )
    plans = by_name(plan.plans_for(readings))
    assert plans["temperature"].params["shape"] == "daylight"
    assert plans["rpm"].params["values"] == "1:70,0:30"
    again = tomllib.loads(dump_plans([(readings, list(plans.values()), None)]))
    columns = again["tables"]["readings"]["columns"]
    assert columns["rpm"]["strategy"] == "state" and columns["rpm"]["avg_rows"] == 20
    with pytest.raises(PlanFileError, match="Unknown shape"):
        columns = {"temperature": {"strategy": "cycle", "shape": "x"}}
        parse_plan({"tables": {"readings": {"columns": columns}}}).plans_for(readings)


def test_correlated_columns_in_a_plan_file(readings):
    columns = {
        "temperature": {"strategy": "walk", "min": 40, "max": 80},
        "rpm": {"strategy": "correlated", "source": "temperature", "factor": 20, "max": 1800},
    }
    plan = parse_plan({"seed": 1, "tables": {"readings": {"columns": columns}}})
    plans = by_name(plan.plans_for(readings))
    assert plans["rpm"].params["source"] == "temperature"
    assert plans["rpm"].params["min"] is None and plans["rpm"].params["max"] == 1800
    text = dump_plans([(readings, list(plans.values()), None)])
    assert "# min =" in text
    again = tomllib.loads(text)["tables"]["readings"]["columns"]["rpm"]
    assert again["source"] == "temperature" and "min" not in again
    with pytest.raises(PlanFileError, match="Choose the column"):
        bad = {"rpm": {"strategy": "correlated"}}
        parse_plan({"tables": {"readings": {"columns": bad}}}).plans_for(readings)


def test_cli_fill_with_correlated_columns(sqlite_db, tmp_path):
    url = f"sqlite:///{sqlite_db}"
    plan = tmp_path / "plan.toml"
    plan.write_text(
        "[tables.readings.columns.temperature]\n"
        'strategy = "walk"\n'
        "null_pct = 0\n"
        "[tables.readings.columns.rpm]\n"
        'strategy = "correlated"\n'
        'source = "temperature"\n'
        "factor = 10\n"
        "offset = 100\n"
    )
    assert main(["fill", "machines", "-n", "2", "--url", url]) == 0
    assert main(["fill", "readings", "-n", "30", "--url", url, "--plan", str(plan)]) == 0
    con = sqlite3.connect(sqlite_db)
    rows = con.execute("SELECT temperature, rpm FROM readings").fetchall()
    con.close()
    assert len(rows) == 30
    assert all(rpm == round(100 + 10 * temp) for temp, rpm in rows)
