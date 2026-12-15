import pytest

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table, list_tables


def test_list_tables(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    assert list_tables(engine) == ["machines", "readings"]


def test_describe_table_reports_keys_and_nullability(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info = describe_table(engine, "readings")
    cols = {c.name: c for c in info.columns}
    assert info.primary_key == ("id",)
    assert cols["id"].primary_key
    assert cols["machine_id"].foreign_key == "machines.id"
    assert cols["machine_id"].nullable is False
    assert cols["temperature"].nullable is True
    assert cols["rpm"].default is not None


def test_describe_table_detects_unique(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    cols = {c.name: c for c in describe_table(engine, "machines").columns}
    assert cols["name"].unique
    assert cols["name"].length == 80


def test_describe_unknown_table(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    with pytest.raises(LookupError):
        describe_table(engine, "nope")


def test_json_valid_checks_mark_json_text_columns():
    from datafaker.db.introspect import _json_valid_columns

    clauses = ["json_valid(`meta`)", "JSON_VALID( `extra_data` ) and 1", "price > 0"]
    assert _json_valid_columns(clauses) == {"meta", "extra_data"}


def test_oracle_number_with_scale_is_decimal():
    from sqlalchemy.dialects import mysql, oracle

    from datafaker.db.introspect import Category, categorize

    assert categorize(oracle.NUMBER(7, 2)) is Category.DECIMAL
    assert categorize(oracle.NUMBER(10)) is Category.INTEGER
    assert categorize(mysql.DOUBLE(10, 2)) is Category.FLOAT


def test_dialects_without_unique_constraint_reflection():
    from datafaker.db.introspect import unique_constraints

    class NoUniques:
        def get_unique_constraints(self, table):
            raise NotImplementedError

    assert unique_constraints(NoUniques(), "t") == []
