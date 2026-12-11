"""Integration tests against a real PostgreSQL. Set DATAFAKER_TEST_PG_URL to run them."""

import os
import uuid

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError

from datafaker.db.engines import make_engine
from datafaker.db.introspect import describe_table
from datafaker.generate.export import TableRequest, export
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import build_generator, insert_rows

PG_URL = os.environ.get("DATAFAKER_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="DATAFAKER_TEST_PG_URL not set")


@pytest.fixture
def pg():
    url = make_url(PG_URL).set(drivername="postgresql+psycopg")
    engine = make_engine(url)
    schema = f"t_{uuid.uuid4().hex[:8]}"
    with engine.begin() as db:
        db.execute(text(f"CREATE SCHEMA {schema}"))
        db.execute(text(f"SET search_path TO {schema}"))
        db.execute(
            text(
                """
                CREATE TYPE mode AS ENUM ('auto', 'manual');
                CREATE TABLE plants (id serial PRIMARY KEY, code varchar(12) UNIQUE NOT NULL);
                CREATE TABLE devices (
                    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                    plant_id int NOT NULL REFERENCES plants(id),
                    mode mode, meta jsonb, price numeric(7,2), ip inet, enabled boolean
                );
                CREATE TABLE telemetry (
                    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    device_id uuid REFERENCES devices(id),
                    reading_time timestamptz NOT NULL,
                    temperature double precision, rpm int
                );
                """
            )
        )
    engine.dispose()
    scoped = make_engine(url.update_query_dict({"options": f"-csearch_path={schema}"}))
    yield url, scoped, schema
    scoped.dispose()
    with make_engine(url).begin() as db:
        db.execute(text(f"DROP SCHEMA {schema} CASCADE"))


def fill(engine, table, n):
    info = describe_table(engine, table)
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=1, locale="es_CL")
    return insert_rows(engine, info, gen, n).inserted


def test_fill_chain_with_postgres_types(pg):
    _, engine, _ = pg
    assert fill(engine, "plants", 10) == 10
    assert fill(engine, "devices", 20) == 20
    assert fill(engine, "telemetry", 500) == 500


def test_sql_export_restores_into_empty_copy(pg):
    url, engine, schema = pg
    fill(engine, "plants", 3)
    script = export(
        engine,
        [TableRequest("plants", 5), TableRequest("devices", 5), TableRequest("telemetry", 20)],
        "sql",
    ).content.decode()
    with engine.begin() as db:
        db.execute(text("TRUNCATE telemetry, devices, plants"))
    raw = engine.raw_connection()
    try:
        with raw.cursor() as cur:
            cur.execute(script)
        raw.commit()
    finally:
        raw.close()
    with engine.begin() as db:
        assert db.execute(text("SELECT count(*) FROM telemetry")).scalar() == 20
        # sequences were moved past the exported keys
        db.execute(text("INSERT INTO plants (code) VALUES ('NEW-1')"))


def test_read_only_session_is_enforced_by_postgres(pg):
    url, _, schema = pg
    ro = make_engine(url.update_query_dict({"options": f"-csearch_path={schema}"}), read_only=True)
    try:
        with pytest.raises(DBAPIError, match="read-only"), ro.begin() as db:
            db.execute(text("INSERT INTO plants (code) VALUES ('X')"))
    finally:
        ro.dispose()


def test_sandbox_from_postgres_to_sqlite(pg, tmp_path):
    from datafaker.generate.sandbox import create_sandbox, new_sqlite_url

    _, engine, _ = pg
    result = create_sandbox(engine, new_sqlite_url(tmp_path / "sb.sqlite"), rows=25, seed=3)
    assert result.rows == {"plants": 25, "devices": 25, "telemetry": 25}
