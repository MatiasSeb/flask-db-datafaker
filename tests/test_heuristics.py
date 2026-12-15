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
