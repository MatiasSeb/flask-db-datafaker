import pytest

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.heuristics import suggest


def col(name, category, **kw):
    base = dict(
        name=name,
        type=category.value.upper(),
        nullable=True,
        default=None,
        primary_key=False,
        autoincrement=False,
        unique=False,
        category=category,
    )
    base.update(kw)
    return ColumnInfo(**base)


@pytest.mark.parametrize(
    ("name", "category", "strategy", "provider"),
    [
        ("email", Category.STRING, "faker", "email"),
        ("userEmail", Category.STRING, "faker", "email"),
        ("first_name", Category.STRING, "faker", "first_name"),
        ("last_name", Category.STRING, "faker", "last_name"),
        ("job_title", Category.STRING, "faker", "job"),
        ("description", Category.TEXT, "faker", "paragraph"),
        ("birth_date", Category.DATE, "faker", "date_of_birth"),
        ("status", Category.STRING, "choice", None),
        ("created_at", Category.DATETIME, "recent", None),
        ("reading_time", Category.DATETIME, "timeseries", None),
        ("fecha_lectura", Category.DATETIME, "timeseries", None),
        ("is_active", Category.BOOLEAN, "boolean", None),
        ("external_id", Category.UUID, "uuid", None),
    ],
)
def test_name_and_type_heuristics(name, category, strategy, provider):
    plan = suggest(col(name, category, length=120))
    assert plan.strategy == strategy
    if provider:
        assert plan.params["provider"] == provider


@pytest.mark.parametrize(
    ("name", "lo", "hi"),
    [("temperature", 15, 95), ("motor_rpm", 0, 3600), ("wind_speed", 0, 30), ("humedad", 20, 90)],
)
def test_industrial_columns_become_sensor_signals(name, lo, hi):
    plan = suggest(col(name, Category.FLOAT))
    assert plan.strategy == "walk"
    assert (plan.params["min"], plan.params["max"]) == (lo, hi)


def test_integer_sensor_has_no_decimals():
    plan = suggest(col("rpm", Category.INTEGER))
    assert plan.strategy == "walk" and plan.params["decimals"] == 0


def test_autoincrement_pk_is_left_to_db():
    plan = suggest(
        col("id", Category.INTEGER, primary_key=True, autoincrement=True, nullable=False)
    )
    assert plan.strategy == "db_default"


def test_manual_integer_pk_uses_sequence():
    plan = suggest(col("id", Category.INTEGER, primary_key=True, autoincrement=False))
    assert plan.strategy == "sequence"


def test_fk_wins_over_name():
    plan = suggest(col("user_email", Category.STRING, foreign_key="users.email"))
    assert plan.strategy == "foreign_key"


def test_decimal_range_fits_precision():
    plan = suggest(col("price", Category.DECIMAL, precision=5, scale=2))
    assert plan.params["max"] == 999
    assert plan.params["decimals"] == 2


def test_enum_uses_its_values():
    plan = suggest(col("kind", Category.ENUM, enum_values=("a", "b")))
    assert plan.strategy == "choice" and plan.params["values"] == "a,b"


def test_codes_use_a_pattern_that_fits():
    assert suggest(col("serial", Category.STRING, length=12)).params["pattern"] == "??-#####"
    assert suggest(col("code", Category.STRING, length=4)).params["pattern"] == "####"


def test_postgres_network_types_are_text():
    from sqlalchemy.dialects import postgresql

    from datafaker.db.introspect import categorize

    assert categorize(postgresql.INET()) is Category.TEXT
    assert suggest(col("ip", Category.TEXT)).params["provider"] == "ipv4"


def test_json_text_column_gets_json():
    from datafaker.db.introspect import Category, ColumnInfo
    from datafaker.generate.heuristics import suggest

    col = ColumnInfo(
        name="meta",
        type="LONGTEXT",
        nullable=True,
        default=None,
        primary_key=False,
        autoincrement=False,
        unique=False,
        category=Category.TEXT,
        json_text=True,
    )
    assert suggest(col).strategy == "json"


@pytest.mark.parametrize(
    ("name", "category", "strategy", "expect"),
    [
        # meters that only go up
        ("energy_kwh", Category.DECIMAL, "counter", {}),
        ("odometer", Category.FLOAT, "counter", {"start": 1000}),
        ("horometro", Category.FLOAT, "counter", {}),
        ("engine_run_hours", Category.FLOAT, "counter", {}),
        ("pieces_produced", Category.INTEGER, "counter", {"decimals": 0}),
        # daily cycles
        ("ambient_temperature", Category.FLOAT, "cycle", {"shape": "sine", "peak_hour": 15}),
        ("humedad_exterior", Category.FLOAT, "cycle", {"peak_hour": 5}),
        ("solar_irradiance", Category.FLOAT, "cycle", {"shape": "daylight"}),
        ("occupancy", Category.INTEGER, "cycle", {"decimals": 0}),
        ("power_demand", Category.FLOAT, "cycle", {}),
        # specific signals win over generic ones
        ("battery_level", Category.FLOAT, "walk", {"min": 20}),
        ("body_temp", Category.FLOAT, "walk", {"min": 36}),
        ("heart_rate", Category.INTEGER, "walk", {"min": 55, "decimals": 0}),
        ("power_factor", Category.FLOAT, "walk", {"max": 1}),
        ("soil_moisture", Category.FLOAT, "walk", {"max": 60}),
        ("water_ph", Category.FLOAT, "walk", {"min": 6.5}),
        ("co2_ppm", Category.INTEGER, "walk", {"min": 400}),
        ("wind_direction", Category.INTEGER, "walk", {"max": 359}),
        ("cpu_pct", Category.FLOAT, "walk", {"max": 100}),
        ("rssi", Category.INTEGER, "walk", {"max": -40}),
        ("temperature", Category.FLOAT, "walk", {"min": 15}),  # unchanged
        # parts and people: around a target
        ("board_thickness", Category.DECIMAL, "normal", {"mean": 100}),
        ("peso", Category.FLOAT, "normal", {"mean": 70}),
    ],
)
def test_profiles_for_many_environments(name, category, strategy, expect):
    plan = suggest(col(name, category, precision=12, scale=2))
    assert plan.strategy == strategy
    for key, value in expect.items():
        assert plan.params[key] == value, key


@pytest.mark.parametrize(
    ("name", "category", "values"),
    [
        ("machine_status", Category.STRING, "running:70,idle:20,fault:5,maintenance:5"),
        ("estado_maquina", Category.STRING, "running:70,idle:20,fault:5,maintenance:5"),
        ("pump_state", Category.INTEGER, "1:70,0:20,2:5,3:5"),
    ],
)
def test_machine_states(name, category, values):
    plan = suggest(col(name, category, length=20))
    assert plan.strategy == "state" and plan.params["values"] == values


def test_plain_status_keeps_its_list_and_alarms_are_rare():
    assert suggest(col("status", Category.STRING, length=20)).strategy == "choice"
    alarm = suggest(col("fault_alarm", Category.BOOLEAN))
    assert alarm.strategy == "boolean" and alarm.params["true_pct"] == 3
    assert suggest(col("has_alarm", Category.INTEGER)).params["true_pct"] == 3


@pytest.mark.parametrize(
    ("name", "strategy", "key", "value"),
    [
        ("shift", "choice", "values", "A,B,C"),
        ("severity", "choice", "values", "low:50,medium:30,high:15,critical:5"),
        ("quality_grade", "choice", "values", "A:70,B:20,C:7,reject:3"),
        ("batch", "pattern", "pattern", "L-######"),
        ("operator", "faker", "provider", "name"),
    ],
)
def test_production_text_columns(name, strategy, key, value):
    plan = suggest(col(name, Category.STRING, length=20))
    assert plan.strategy == strategy and plan.params[key] == value


def test_short_batch_column_gets_digits_only():
    assert suggest(col("lote", Category.STRING, length=6)).params["pattern"] == "######"


def test_decimal_profiles_fit_the_column():
    plan = suggest(col("energy_kwh", Category.DECIMAL, precision=6, scale=1))
    assert plan.params["decimals"] == 1
