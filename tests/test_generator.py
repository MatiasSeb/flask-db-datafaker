import datetime as dt
import uuid
from decimal import Decimal

import pytest

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.generator import GenerationError, RowGenerator
from datafaker.generate.heuristics import ColumnPlan
from datafaker.generate.strategies import default_params, parse_params


def col(name, category, **kw):
    base = dict(
        name=name,
        type="X",
        nullable=False,
        default=None,
        primary_key=False,
        autoincrement=False,
        unique=False,
        category=category,
    )
    base.update(kw)
    return ColumnInfo(**base)


def plan(c, strategy, **params):
    merged = default_params(strategy)
    merged.update(params)
    return ColumnPlan(c, strategy, merged)


def test_same_seed_same_rows():
    plans = [
        plan(col("name", Category.STRING, length=50), "faker", provider="name"),
        plan(col("temp", Category.FLOAT), "walk", min=0, max=100, step=2),
    ]
    a = RowGenerator(plans, seed=42).rows(20)
    b = RowGenerator(plans, seed=42).rows(20)
    assert a == b
    assert RowGenerator(plans, seed=43).rows(20) != a


def test_walk_stays_in_range_and_moves_gradually():
    p = plan(col("temp", Category.FLOAT), "walk", min=10, max=20, step=0.5, decimals=3)
    values = [r["temp"] for r in RowGenerator([p], seed=1).rows(2000)]
    assert all(10 <= v <= 20 for v in values)
    assert max(abs(a - b) for a, b in zip(values, values[1:], strict=False)) <= 0.5 + 1e-3


def test_unique_strings_never_repeat_even_with_tiny_domain():
    p = plan(col("code", Category.STRING, length=8, unique=True), "choice", values="a,b")
    values = [r["code"] for r in RowGenerator([p], seed=1).rows(50)]
    assert len(set(values)) == 50
    assert all(len(v) <= 8 for v in values)


def test_unique_respects_existing_values():
    p = plan(col("n", Category.INTEGER, unique=True), "int_range", min=1, max=3)
    gen = RowGenerator([p], seed=1, existing_unique={"n": {1, 2, 3}})
    assert [r["n"] for r in gen.rows(3)] == [4, 5, 6]


def test_sequence_and_timeseries():
    now = dt.datetime(2026, 1, 1, 12, 0, 0)
    plans = [
        plan(col("id", Category.INTEGER), "sequence", start=10, step=5),
        plan(col("at", Category.DATETIME), "timeseries", interval=60),
    ]
    rows = RowGenerator(plans, seed=1, now=now).rows(3)
    assert [r["id"] for r in rows] == [10, 15, 20]
    assert [r["at"] for r in rows] == [
        now - dt.timedelta(minutes=2),
        now - dt.timedelta(minutes=1),
        now,
    ]


def test_foreign_key_uses_existing_values():
    p = plan(col("machine_id", Category.INTEGER, foreign_key="machines.id"), "foreign_key")
    rows = RowGenerator([p], seed=1, fk_values={"machine_id": [7, 8]}).rows(30)
    assert {r["machine_id"] for r in rows} <= {7, 8}


def test_foreign_key_to_empty_table_is_explained():
    p = plan(col("machine_id", Category.INTEGER, foreign_key="machines.id"), "foreign_key")
    with pytest.raises(GenerationError, match="Fill that table first"):
        RowGenerator([p], fk_values={"machine_id": []})


def test_db_default_columns_are_omitted():
    plans = [
        ColumnPlan(col("id", Category.INTEGER), "db_default"),
        plan(col("v", Category.INTEGER), "int_range"),
    ]
    assert list(RowGenerator(plans, seed=1).rows(1)[0]) == ["v"]


def test_null_pct():
    p = plan(col("v", Category.INTEGER, nullable=True), "int_range")
    p.null_pct = 100
    assert RowGenerator([p], seed=1).rows(5) == [{"v": None}] * 5


def test_coercion_by_type():
    plans = [
        plan(col("price", Category.DECIMAL, scale=2), "float_range", min=1, max=2, decimals=4),
        plan(col("born", Category.DATE), "faker", provider="date_of_birth"),
        plan(col("seen", Category.DATETIME), "faker", provider="date_of_birth"),
        plan(col("guid", Category.UUID), "uuid"),
        plan(col("payload", Category.TEXT), "json"),
        plan(col("flag", Category.INTEGER), "boolean"),
    ]
    row = RowGenerator(plans, seed=1).rows(1)[0]
    assert isinstance(row["price"], Decimal) and row["price"].as_tuple().exponent == -2
    assert type(row["born"]) is dt.date
    assert isinstance(row["seen"], dt.datetime)
    assert isinstance(row["guid"], uuid.UUID)
    assert row["payload"].startswith("{")
    assert row["flag"] in (0, 1)


def test_locale_is_validated():
    with pytest.raises(GenerationError):
        RowGenerator([], locale="xx_XX")


def test_parse_params_validates():
    assert parse_params("int_range", {"min": "5", "max": ""}) == {"min": 5, "max": 1000}
    with pytest.raises(ValueError, match="whole number"):
        parse_params("int_range", {"min": "a"})
    with pytest.raises(ValueError, match="lower than"):
        parse_params("int_range", {"min": "9", "max": "1"})
    with pytest.raises(ValueError, match="Unknown provider"):
        parse_params("faker", {"provider": "__class__"})


def test_pattern():
    p = plan(col("code", Category.STRING, length=8), "pattern", pattern="??-###")
    value = RowGenerator([p], seed=1).rows(1)[0]["code"]
    assert len(value) == 6 and value[2] == "-" and value[:2].isupper() and value[3:].isdigit()


def test_timeseries_restarts_on_each_run_and_never_goes_past_now():
    now = dt.datetime(2026, 1, 1, 12, 0, 0)
    p = plan(col("at", Category.DATETIME), "timeseries", interval=60)
    gen = RowGenerator([p], seed=1, now=now)
    for _ in range(3):  # like streaming ticks
        batch = [r["at"] for b in gen.iter_batches(2, 1000) for r in b]
        assert batch == [now - dt.timedelta(minutes=1), now]
    assert [r["at"] for r in gen.rows(2)] == [now - dt.timedelta(minutes=1), now]
    batches = [r["at"] for b in gen.iter_batches(5, 2) for r in b]
    assert batches[-1] == now and batches[0] == now - dt.timedelta(minutes=4)
