import datetime as dt
import uuid
from decimal import Decimal
from zoneinfo import ZoneInfo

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


# -- walk per group ------------------------------------------------------------------


def grouped_plans(**walk):
    return [
        plan(col("machine_id", Category.INTEGER), "choice", values="1,2,3,4"),
        plan(
            col("temp", Category.FLOAT),
            "walk",
            min=20,
            max=90,
            step=0.5,
            decimals=3,
            group_by="machine_id",
            **walk,
        ),
    ]


def by_group(rows, column="temp"):
    series = {}
    for r in rows:
        series.setdefault(r["machine_id"], []).append(r[column])
    return series


def test_walk_with_group_by_keeps_one_signal_per_group():
    rows = RowGenerator(grouped_plans(), seed=7).rows(2000)
    series = by_group(rows)
    assert set(series) == {1, 2, 3, 4}
    for values in series.values():
        # each machine moves gradually from its own previous value
        assert max(abs(a - b) for a, b in zip(values, values[1:], strict=False)) <= 0.5 + 1e-3
    starts = [values[0] for values in series.values()]
    assert len(set(starts)) == 4  # each group has its own starting point


def test_walk_group_by_is_reproducible_and_columns_keep_their_order():
    a = RowGenerator(grouped_plans(), seed=7).rows(50)
    assert a == RowGenerator(grouped_plans(), seed=7).rows(50)
    assert list(a[0]) == ["machine_id", "temp"]
    # the group column may also come after the walk in the table
    reversed_plans = list(reversed(grouped_plans()))
    rows = RowGenerator(reversed_plans, seed=7).rows(5)
    assert list(rows[0]) == ["temp", "machine_id"]


def test_walk_without_group_by_is_unchanged():
    p = plan(col("temp", Category.FLOAT), "walk", min=0, max=100, step=2)
    legacy = {k: v for k, v in p.params.items() if k != "group_by"}
    old_style = ColumnPlan(p.column, "walk", legacy)
    assert RowGenerator([old_style], seed=3).rows(30) == RowGenerator([p], seed=3).rows(30)


def test_walk_group_by_must_name_a_generated_column():
    walk = plan(col("temp", Category.FLOAT), "walk", group_by="machine")
    with pytest.raises(GenerationError, match="per machine"):
        RowGenerator([walk])


# -- time zone and continuous time series -------------------------------------------


def test_times_default_to_utc_and_follow_the_time_zone(monkeypatch):
    monkeypatch.delenv("DATAFAKER_TIMEZONE", raising=False)
    utc = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    assert abs((RowGenerator([]).now - utc).total_seconds()) < 5
    santiago = RowGenerator([], timezone="America/Santiago").now
    offset = dt.datetime.now(ZoneInfo("America/Santiago")).utcoffset()
    assert abs((santiago - (utc + offset)).total_seconds()) < 5
    monkeypatch.setenv("DATAFAKER_TIMEZONE", "America/Santiago")
    assert abs((RowGenerator([]).now - santiago).total_seconds()) < 5
    with pytest.raises(GenerationError, match="Unknown time zone"):
        RowGenerator([], timezone="Mars/Olympus")


def test_continuous_time_series_moves_forward_from_the_last_time():
    ts = plan(col("at", Category.DATETIME), "timeseries", interval=5)
    gen = RowGenerator([ts], now=dt.datetime(2026, 1, 1, 12, 0, 0))
    gen.continuous = True
    gen.last_time["at"] = dt.datetime(2026, 1, 1, 11, 59, 0)
    first = [r["at"] for r in gen.rows(12)]
    assert first[0] > dt.datetime(2026, 1, 1, 11, 59, 0)
    assert first[-1] == dt.datetime(2026, 1, 1, 12, 0, 0)
    gen.now = dt.datetime(2026, 1, 1, 12, 0, 5)
    second = [r["at"] for r in gen.rows(12)]
    times = first + second
    assert all(a < b for a, b in zip(times, times[1:], strict=False))
    assert second[-1] == dt.datetime(2026, 1, 1, 12, 0, 5)


def test_continuous_time_series_without_history_ends_now():
    ts = plan(col("at", Category.DATETIME), "timeseries", interval=10)
    gen = RowGenerator([ts], now=dt.datetime(2026, 1, 1, 12, 0, 0))
    gen.continuous = True
    times = [r["at"] for r in gen.rows(3)]
    assert times == [dt.datetime(2026, 1, 1, 11, 59, s) for s in (40, 50)] + [
        dt.datetime(2026, 1, 1, 12, 0, 0)
    ]


def test_columns_that_store_a_zone_get_aware_times():
    ts = plan(col("at", Category.DATETIME, timezone=True), "timeseries", interval=60)
    row = RowGenerator([ts], timezone="America/Santiago").rows(1)[0]
    assert row["at"].tzinfo == ZoneInfo("America/Santiago")
    utc_now = dt.datetime.now(dt.UTC)
    assert abs((row["at"] - utc_now).total_seconds()) < 5


# -- industrial profiles -----------------------------------------------------------


def test_counter_only_goes_up_and_keeps_one_meter_per_group():
    plans = [
        plan(col("machine_id", Category.INTEGER), "choice", values="1,2,3"),
        plan(
            col("kwh", Category.FLOAT),
            "counter",
            start=100,
            min_increase=0.5,
            max_increase=2,
            group_by="machine_id",
        ),
    ]
    series = by_group(RowGenerator(plans, seed=4).rows(600), "kwh")
    assert set(series) == {1, 2, 3}
    for values in series.values():
        steps = [b - a for a, b in zip(values, values[1:], strict=False)]
        assert all(0.5 - 1e-6 <= s <= 2 + 1e-6 for s in steps)
        assert values[0] >= 100
    assert len({values[0] for values in series.values()}) == 3


def test_counter_without_group_starts_at_start():
    p = plan(col("pieces", Category.INTEGER), "counter", start=10, max_increase=3, decimals=0)
    values = [r["pieces"] for r in RowGenerator([p], seed=1).rows(50)]
    assert values[0] == 10 and values == sorted(values)
    assert all(isinstance(v, int) for v in values)


def test_cycle_follows_the_time_column():
    start = dt.datetime(2026, 6, 1, 0, 0)
    plans = [
        plan(col("solar", Category.FLOAT), "cycle", max=1000, shape="daylight", peak_hour=12),
        plan(col("air_temp", Category.FLOAT), "cycle", min=5, max=25, peak_hour=15),
        plan(col("at", Category.DATETIME), "timeseries", interval=3600),
    ]
    rows = RowGenerator(plans, seed=1, now=start + dt.timedelta(hours=23)).rows(24)
    by_hour = {r["at"].hour: r for r in rows}
    assert by_hour[12]["solar"] == 1000 and by_hour[0]["solar"] == 0 and by_hour[21]["solar"] == 0
    assert 0 < by_hour[9]["solar"] < 1000
    assert by_hour[15]["air_temp"] == 25 and by_hour[3]["air_temp"] == 5
    assert all(5 <= r["air_temp"] <= 25 for r in rows)


def test_cycle_noise_stays_inside_the_range_and_weekly_period():
    monday_noon = dt.datetime(2026, 12, 14, 12)  # a Monday
    p = plan(
        col("traffic", Category.FLOAT), "cycle", min=0, max=100, period_hours=168, peak_hour=12
    )
    assert RowGenerator([p], seed=1, now=monday_noon).rows(1)[0]["traffic"] == 100
    thursday = monday_noon + dt.timedelta(days=3, hours=12)  # half a week later: the low
    assert RowGenerator([p], seed=1, now=thursday).rows(1)[0]["traffic"] == 0
    noisy = plan(col("v", Category.FLOAT), "cycle", min=0, max=10, noise=5)
    assert all(0 <= r["v"] <= 10 for r in RowGenerator([noisy], seed=2).rows(500))


def test_normal_measurements_cluster_around_the_target():
    p = plan(col("thickness", Category.FLOAT), "normal", mean=25, stddev=0.3, decimals=3)
    values = [r["thickness"] for r in RowGenerator([p], seed=5).rows(2000)]
    mean = sum(values) / len(values)
    assert abs(mean - 25) < 0.05
    assert sum(abs(v - 25) <= 0.9 for v in values) / len(values) > 0.99  # within 3 sigma


def test_spikes_leave_the_range_and_the_signal_goes_on():
    walk = plan(col("temp", Category.FLOAT), "walk", min=20, max=80, step=1, spike_pct=10)
    values = [r["temp"] for r in RowGenerator([walk], seed=3).rows(1000)]
    spikes = [v for v in values if v > 80]
    assert 50 < len(spikes) < 160
    assert all(v <= 80 + 60 * 0.5 + 0.01 for v in spikes)
    normal = [v for v in values if v <= 80]
    assert min(normal) >= 20
    out_of_spec = plan(col("d", Category.FLOAT), "normal", mean=10, stddev=1, spike_pct=5)
    rows = RowGenerator([out_of_spec], seed=3).rows(1000)
    assert 20 < sum(abs(r["d"] - 10) > 3.4 for r in rows) < 90


def test_plans_without_spikes_keep_their_values():
    p = plan(col("temp", Category.FLOAT), "walk", min=0, max=100, step=2)
    legacy = ColumnPlan(p.column, "walk", {k: v for k, v in p.params.items() if k != "spike_pct"})
    assert RowGenerator([legacy], seed=3).rows(30) == RowGenerator([p], seed=3).rows(30)


def test_spikes_still_fit_a_numeric_column():
    c = col("temp", Category.DECIMAL, precision=4, scale=1)
    p = plan(c, "walk", min=900, max=999.9, step=5, decimals=1, spike_pct=50)
    values = [r["temp"] for r in RowGenerator([p], seed=1).rows(200)]
    assert max(values) == Decimal("999.9")


def test_machine_state_lasts_a_while_per_group():
    plans = [
        plan(col("machine_id", Category.INTEGER), "choice", values="1,2"),
        plan(
            col("status", Category.STRING, length=20),
            "state",
            values="running:70,idle:20,fault:10",
            avg_rows=10,
            group_by="machine_id",
        ),
    ]
    rows = RowGenerator(plans, seed=2).rows(2000)
    for values in by_group(rows, "status").values():
        assert set(values) <= {"running", "idle", "fault"}
        changes = sum(a != b for a, b in zip(values, values[1:], strict=False))
        assert len(values) / 20 < changes < len(values) / 5  # about one change every 10 rows
        runs = "".join(v[0] for v in values)
        assert runs.count("r") > runs.count("f")  # weights are respected


def test_machine_state_codes_in_an_integer_column():
    p = plan(col("state", Category.INTEGER), "state", values="1:70,0:20,2:10", avg_rows=3)
    values = {r["state"] for r in RowGenerator([p], seed=1).rows(300)}
    assert values == {0, 1, 2}


def test_weighted_choice_and_values_with_colons():
    p = plan(col("grade", Category.STRING, length=10), "choice", values="A:90,B:10")
    values = [r["grade"] for r in RowGenerator([p], seed=1).rows(1000)]
    assert 850 < values.count("A") < 950
    url = plan(col("u", Category.STRING, length=40), "choice", values="http://a,08:30:1")
    assert {r["u"] for r in RowGenerator([url], seed=1).rows(50)} == {"http://a", "08:30"}


@pytest.mark.parametrize(
    ("strategy", "raw", "message"),
    [
        ("counter", {"min_increase": "3", "max_increase": "1"}, "Increases"),
        ("counter", {"min_increase": "-1"}, "Increases"),
        ("cycle", {"period_hours": "0"}, "Period"),
        ("cycle", {"noise": "-1"}, "Noise"),
        ("cycle", {"shape": "square"}, "Unknown shape"),
        ("normal", {"stddev": "-2"}, "Spread"),
        ("walk", {"spike_pct": "120"}, "spikes"),
        ("state", {"avg_rows": "0"}, "at least 1"),
        ("state", {"values": " , "}, "at least one value"),
        ("choice", {"values": "a:-1,b"}, "cannot be negative"),
        ("choice", {"values": "a:0,b:0"}, "above 0"),
    ],
)
def test_new_settings_are_validated(strategy, raw, message):
    with pytest.raises(ValueError, match=message):
        parse_params(strategy, raw)


# -- correlated columns -------------------------------------------------------------


def test_correlated_follows_its_source_in_the_same_row():
    temp = plan(col("temp", Category.FLOAT), "walk", min=40, max=80, step=1)
    power = plan(col("power", Category.FLOAT), "correlated", source="temp", factor=2, offset=10)
    rows = RowGenerator([power, temp], seed=5).rows(200)
    assert list(rows[0]) == ["power", "temp"]  # table order is kept
    assert all(r["power"] == round(10 + 2 * r["temp"], 2) for r in rows)


def test_correlated_noise_exponent_and_limits():
    speed = plan(col("speed", Category.FLOAT), "float_range", min=0, max=120)
    fuel = plan(
        col("fuel", Category.FLOAT),
        "correlated",
        source="speed",
        factor=0.001,
        exponent=2,
        offset=2,
        noise=0.5,
        min=2.5,
        max=12,
    )
    rows = RowGenerator([speed, fuel], seed=9).rows(500)
    for r in rows:
        expected = 2 + 0.001 * r["speed"] ** 2
        assert 2.5 <= r["fuel"] <= 12
        assert abs(r["fuel"] - min(max(expected, 2.5), 12)) <= 0.5 + 0.01
    assert len({r["fuel"] for r in rows}) > 100


def test_correlated_maps_a_machine_state_and_chains():
    status = plan(col("status", Category.STRING, length=20), "state", values="running,idle,fault")
    power = plan(
        col("power", Category.FLOAT),
        "correlated",
        source="status",
        map="running:45,idle:5,fault:0",
    )
    heat = plan(col("heat", Category.INTEGER), "correlated", source="power", factor=0.5, offset=20)
    rows = RowGenerator([heat, power, status], seed=2).rows(300)
    expected = {"running": 45, "idle": 5, "fault": 0}
    assert all(r["power"] == expected[r["status"]] for r in rows)
    assert all(r["heat"] == round(20 + 0.5 * r["power"]) for r in rows)
    assert {r["status"] for r in rows} == set(expected)


def test_correlated_null_source_and_decimal_source():
    temp = ColumnPlan(col("temp", Category.FLOAT, nullable=True), "walk", default_params("walk"))
    temp.null_pct = 50
    optional = plan(col("a", Category.FLOAT, nullable=True), "correlated", source="temp", offset=1)
    required = plan(col("b", Category.FLOAT), "correlated", source="temp", offset=1)
    rows = RowGenerator([temp, optional, required], seed=4).rows(100)
    nulls = [r for r in rows if r["temp"] is None]
    assert nulls and all(r["a"] is None and r["b"] == 1 for r in nulls)
    price = plan(col("price", Category.DECIMAL, precision=8, scale=2), "float_range", min=1, max=9)
    tax = plan(col("tax", Category.DECIMAL, scale=2), "correlated", source="price", factor=0.19)
    for r in RowGenerator([price, tax], seed=1).rows(20):
        assert r["tax"] == (r["price"] * Decimal("0.19")).quantize(Decimal("0.01"))


def test_correlated_keeps_other_columns_unchanged():
    base = [
        plan(col("temp", Category.FLOAT), "walk"),
        plan(col("rpm", Category.INTEGER), "int_range"),
    ]
    extra = plan(col("power", Category.FLOAT), "correlated", source="temp")
    before = RowGenerator(base, seed=8).rows(30)
    after = RowGenerator([extra, *base], seed=8).rows(30)
    assert [{k: r[k] for k in ("temp", "rpm")} for r in after] == before


@pytest.mark.parametrize(
    ("plans", "message"),
    [
        ([("a", "missing")], "follows missing"),
        ([("a", "a")], "cannot follow itself"),
        ([("a", "b"), ("b", "a")], "loop: a -> b -> a"),
    ],
)
def test_correlated_mistakes_are_clear(plans, message):
    built = [plan(col(n, Category.FLOAT), "correlated", source=s) for n, s in plans]
    with pytest.raises(GenerationError, match=message):
        RowGenerator(built)


def test_correlated_text_source_needs_a_map():
    shift = plan(col("shift", Category.STRING, length=5), "choice", values="day,night")
    load = plan(col("load", Category.FLOAT), "correlated", source="shift", map="day:80")
    with pytest.raises(GenerationError, match="not a number"):
        RowGenerator([shift, load], seed=1).rows(50)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({}, "Choose the column"),
        ({"source": "t", "noise": "-1"}, "Noise"),
        ({"source": "t", "map": "running"}, "Give a number for running"),
        ({"source": "t", "min": "5", "max": "1"}, "Min must be lower"),
    ],
)
def test_correlated_settings_are_validated(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_params("correlated", raw)


def test_correlated_blank_limits_mean_none():
    params = parse_params("correlated", {"source": "temp", "min": "", "max": "90"})
    assert params["min"] is None and params["max"] == 90.0
