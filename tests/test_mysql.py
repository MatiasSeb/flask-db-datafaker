"""Integration tests against a real MySQL or MariaDB. Set DATAFAKER_TEST_MYSQL_URL to run them.

CI runs them twice, once against MySQL and once against MariaDB.
"""

import os
import sqlite3
import uuid

import pytest
from servers import check_rows_per_parent
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError

from datafaker.db.engines import database_enforces_read_only, make_engine
from datafaker.db.introspect import Category, describe_table
from datafaker.generate.export import ExportFormat, TableRequest, export
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import build_generator, insert_rows

MYSQL_URL = os.environ.get("DATAFAKER_TEST_MYSQL_URL")
pytestmark = pytest.mark.skipif(not MYSQL_URL, reason="DATAFAKER_TEST_MYSQL_URL not set")


def server_url():
    return make_url(MYSQL_URL).set(drivername="mysql+pymysql")


@pytest.fixture
def my():
    """Three related tables with MySQL types, named with a fresh prefix and dropped after."""
    url = server_url()
    engine = make_engine(url)
    p = f"t{uuid.uuid4().hex[:8]}"
    names = {"plants": f"{p}_plants", "devices": f"{p}_devices", "telemetry": f"{p}_telemetry"}
    with engine.begin() as db:
        db.execute(
            text(
                f"""
                CREATE TABLE {names["plants"]} (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    code VARCHAR(12) NOT NULL UNIQUE,
                    installed_at DATETIME
                ) ENGINE=InnoDB
                """
            )
        )
        db.execute(
            text(
                f"""
                CREATE TABLE {names["devices"]} (
                    uuid CHAR(36) PRIMARY KEY,
                    plant_id INT NOT NULL,
                    mode ENUM('auto', 'manual'),
                    meta JSON,
                    price DECIMAL(7, 2),
                    enabled BOOLEAN,
                    notes TEXT,
                    FOREIGN KEY (plant_id) REFERENCES {names["plants"]} (id)
                ) ENGINE=InnoDB
                """
            )
        )
        db.execute(
            text(
                f"""
                CREATE TABLE {names["telemetry"]} (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    device_uuid CHAR(36),
                    reading_time DATETIME(6) NOT NULL,
                    temperature DOUBLE,
                    rpm INT,
                    FOREIGN KEY (device_uuid) REFERENCES {names["devices"]} (uuid)
                ) ENGINE=InnoDB
                """
            )
        )
    yield url, engine, names
    with engine.begin() as db:
        for table in reversed(list(names.values())):
            db.execute(text(f"DROP TABLE IF EXISTS {table}"))
    engine.dispose()


def fill(engine, table, n):
    info = describe_table(engine, table)
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=1, locale="es_CL")
    return insert_rows(engine, info, gen, n).inserted


def count(engine, table):
    with engine.connect() as db:
        return db.execute(text(f"SELECT count(*) FROM {table}")).scalar()  # noqa: S608


def test_introspection_sees_mysql_types(my):
    _, engine, names = my
    plants = {c.name: c for c in describe_table(engine, names["plants"]).columns}
    assert plants["id"].generated_by_db
    assert plants["code"].unique
    devices = {c.name: c for c in describe_table(engine, names["devices"]).columns}
    assert devices["plant_id"].foreign_key == f"{names['plants']}.id"
    assert devices["mode"].category is Category.ENUM
    assert devices["mode"].enum_values == ("auto", "manual")
    assert devices["price"].category is Category.DECIMAL
    assert suggest(devices["uuid"]).strategy == "uuid"
    assert suggest(devices["meta"]).strategy == "json"  # JSON on MySQL, checked text on MariaDB


def test_fill_chain_with_mysql_types(my):
    _, engine, names = my
    assert fill(engine, names["plants"], 10) == 10
    assert fill(engine, names["devices"], 20) == 20
    assert fill(engine, names["telemetry"], 500) == 500
    with engine.connect() as db:
        orphans = db.execute(
            text(
                f"SELECT count(*) FROM {names['telemetry']} t "  # noqa: S608
                f"LEFT JOIN {names['devices']} d ON d.uuid = t.device_uuid "
                "WHERE t.device_uuid IS NOT NULL AND d.uuid IS NULL"
            )
        ).scalar()
    assert orphans == 0


def test_second_fill_keeps_unique_values_unique(my):
    _, engine, names = my
    fill(engine, names["plants"], 30)
    fill(engine, names["plants"], 30)  # same seed: must not collide with the first run
    with engine.connect() as db:
        distinct = db.execute(text(f"SELECT count(DISTINCT code) FROM {names['plants']}")).scalar()  # noqa: S608
    assert distinct == 60


def test_read_only_session_is_enforced_by_mysql(my):
    url, _, names = my
    assert database_enforces_read_only(url)
    ro = make_engine(url, read_only=True)
    try:
        with pytest.raises(DBAPIError, match="(?i)read.only"), ro.begin() as db:
            db.execute(text(f"INSERT INTO {names['plants']} (code) VALUES ('X')"))  # noqa: S608
        with ro.connect() as db:  # reading still works
            db.execute(text(f"SELECT count(*) FROM {names['plants']}"))  # noqa: S608
    finally:
        ro.dispose()
    assert count(make_engine(url), names["plants"]) == 0


def test_sql_export_restores_into_empty_tables(my):
    from pymysql.constants import CLIENT
    from sqlalchemy import create_engine

    url, engine, names = my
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

    runner = create_engine(url, connect_args={"client_flag": CLIENT.MULTI_STATEMENTS})
    raw = runner.raw_connection()
    try:
        with raw.cursor() as cur:
            cur.execute(script)
            while cur.nextset():
                pass
        raw.commit()
    finally:
        raw.close()
        runner.dispose()

    assert count(engine, names["telemetry"]) == 20
    with engine.begin() as db:
        # the auto-increment counter moved past the exported keys
        db.execute(text(f"INSERT INTO {names['plants']} (code) VALUES ('NEW-1')"))  # noqa: S608


def test_sqlite_export_and_sandbox_from_mysql(my, tmp_path):
    from datafaker.generate.sandbox import create_sandbox, new_sqlite_url

    url, engine, names = my
    ro = make_engine(url, read_only=True)
    try:
        file = export(
            ro,
            [TableRequest(n, 15) for n in names.values()],
            ExportFormat.SQLITE,
            seed=2,
        )
        out = tmp_path / "dataset.sqlite"
        out.write_bytes(file.content)
        con = sqlite3.connect(out)
        try:
            assert con.execute(f"SELECT count(*) FROM {names['telemetry']}").fetchone()[0] == 15  # noqa: S608
        finally:
            con.close()

        result = create_sandbox(
            ro,
            new_sqlite_url(tmp_path / "sb.sqlite"),
            tables=list(names.values()),
            rows=25,
            seed=3,
        )
        assert set(result.tables) == set(names.values())
        assert all(n == 25 for n in result.rows.values())
    finally:
        ro.dispose()


def test_rows_per_parent_counts_rows_in_the_table(my):
    _, engine, names = my
    check_rows_per_parent(engine, names["plants"], names["devices"])
