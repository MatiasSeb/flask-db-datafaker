"""Integration tests against a real SQL Server. Set DATAFAKER_TEST_MSSQL_URL to run them.

Needs pyodbc and Microsoft's ODBC Driver 18 for SQL Server, as CI installs them.
"""

import os
import uuid

import pytest
from servers import check_rows_per_parent, check_sqlite_export_and_sandbox, count, fill
from sqlalchemy import make_url, text

from datafaker.db.engines import database_enforces_read_only, make_engine
from datafaker.db.introspect import Category, describe_table
from datafaker.generate.export import ExportFormat, TableRequest, export

MSSQL_URL = os.environ.get("DATAFAKER_TEST_MSSQL_URL")
pytestmark = pytest.mark.skipif(not MSSQL_URL, reason="DATAFAKER_TEST_MSSQL_URL not set")


@pytest.fixture
def ms():
    """Three related tables with SQL Server types, named with a fresh prefix and dropped after."""
    url = make_url(MSSQL_URL).set(drivername="mssql+pyodbc")
    engine = make_engine(url)
    p = f"t{uuid.uuid4().hex[:8]}"
    names = {"plants": f"{p}_plants", "devices": f"{p}_devices", "telemetry": f"{p}_telemetry"}
    with engine.begin() as db:
        db.execute(
            text(
                f"""
                CREATE TABLE {names["plants"]} (
                    id INT IDENTITY(1, 1) PRIMARY KEY,
                    code NVARCHAR(12) NOT NULL UNIQUE,
                    installed_at DATETIME2
                );
                CREATE TABLE {names["devices"]} (
                    id UNIQUEIDENTIFIER PRIMARY KEY DEFAULT NEWID(),
                    plant_id INT NOT NULL REFERENCES {names["plants"]} (id),
                    price DECIMAL(7, 2),
                    enabled BIT,
                    notes NVARCHAR(MAX)
                );
                CREATE TABLE {names["telemetry"]} (
                    id BIGINT IDENTITY(1, 1) PRIMARY KEY,
                    device_id UNIQUEIDENTIFIER REFERENCES {names["devices"]} (id),
                    reading_time DATETIMEOFFSET NOT NULL,
                    temperature FLOAT,
                    rpm INT
                );
                """
            )
        )
    yield url, engine, names
    with engine.begin() as db:
        for table in reversed(list(names.values())):
            db.execute(text(f"DROP TABLE IF EXISTS {table}"))
    engine.dispose()


def test_introspection_sees_mssql_types(ms):
    _, engine, names = ms
    plants = {c.name: c for c in describe_table(engine, names["plants"]).columns}
    assert plants["id"].generated_by_db
    assert plants["code"].unique
    devices = {c.name: c for c in describe_table(engine, names["devices"]).columns}
    assert devices["plant_id"].foreign_key == f"{names['plants']}.id"
    assert devices["id"].category is Category.UUID
    assert devices["price"].category is Category.DECIMAL
    assert devices["enabled"].category is Category.BOOLEAN


def test_fill_chain_with_mssql_types(ms):
    _, engine, names = ms
    assert fill(engine, names["plants"], 10) == 10
    assert fill(engine, names["devices"], 20) == 20
    assert fill(engine, names["telemetry"], 500) == 500
    orphans = count(
        engine,
        f"{names['telemetry']} t LEFT JOIN {names['devices']} d ON d.id = t.device_id",
        "WHERE t.device_id IS NOT NULL AND d.id IS NULL",
    )
    assert orphans == 0


def test_second_fill_keeps_unique_values_unique(ms):
    _, engine, names = ms
    fill(engine, names["plants"], 30)
    fill(engine, names["plants"], 30)  # same seed: must not collide with the first run
    with engine.connect() as db:
        distinct = db.execute(text(f"SELECT count(DISTINCT code) FROM {names['plants']}")).scalar()  # noqa: S608
    assert distinct == 60


def test_mssql_read_only_is_enforced_by_the_app(ms):
    url, _, _ = ms
    assert not database_enforces_read_only(url)


def test_sql_export_restores_into_empty_tables(ms):
    _, engine, names = ms
    fill(engine, names["plants"], 3)
    requests = [
        TableRequest(names["plants"], 5),
        TableRequest(names["devices"], 5),
        TableRequest(names["telemetry"], 20),
    ]
    script = export(engine, requests, ExportFormat.SQL).content.decode()
    with engine.begin() as db:
        for table in reversed(list(names.values())):
            db.execute(text(f"DELETE FROM {table}"))  # noqa: S608
        db.exec_driver_sql(script)  # one batch: SQL Server runs every statement in it
    assert count(engine, names["telemetry"]) == 20
    with engine.begin() as db:
        # the identity counter moved past the exported keys
        db.execute(text(f"INSERT INTO {names['plants']} (code) VALUES ('NEW-1')"))  # noqa: S608


def test_sqlite_export_and_sandbox_from_mssql(ms, tmp_path):
    _, engine, names = ms
    check_sqlite_export_and_sandbox(engine, list(names.values()), tmp_path)


def test_rows_per_parent_counts_rows_in_the_table(ms):
    _, engine, names = ms
    check_rows_per_parent(engine, names["plants"], names["devices"])
