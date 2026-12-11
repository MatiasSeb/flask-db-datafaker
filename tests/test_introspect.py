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
