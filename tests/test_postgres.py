"""Integration tests against a real PostgreSQL. Set DATAFAKER_TEST_PG_URL to run them."""

import os
import uuid

import pytest
from servers import check_rows_per_parent
from sqlalchemy import URL, inspect, make_url, text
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


@pytest.fixture
def pg_with_checks(pg):
    url, engine, schema = pg
    with engine.begin() as db:
        db.execute(
            text(
                """
                ALTER TABLE plants ADD CONSTRAINT ck_code CHECK (code <> '');
                ALTER TABLE telemetry ADD CONSTRAINT uq_dev_time UNIQUE (device_id, reading_time);
                CREATE INDEX ix_telemetry_time ON telemetry (reading_time DESC);
                CREATE INDEX ix_plants_lower ON plants (lower(code));
                """
            )
        )
    return url, engine, schema


def test_sandbox_into_postgres_keeps_checks_and_indexes(pg_with_checks):
    from datafaker.generate.sandbox import create_sandbox

    url, engine, _ = pg_with_checks
    target_schema = f"sb_{uuid.uuid4().hex[:8]}"
    with make_engine(url).begin() as db:
        db.execute(text(f"CREATE SCHEMA {target_schema}"))
    target_url = url.update_query_dict({"options": f"-csearch_path={target_schema}"})
    try:
        result = create_sandbox(engine, target_url, rows=20, seed=4)
        assert result.rows == {"plants": 20, "devices": 20, "telemetry": 20}
        assert result.skipped == ["plants: index ix_plants_lower (an expression index)"]
        target = make_engine(target_url)
        try:
            insp = inspect(target)
            assert [c["name"] for c in insp.get_check_constraints("plants")] == ["ck_code"]
            assert {i["name"] for i in insp.get_indexes("telemetry")} >= {"ix_telemetry_time"}
            assert [u["column_names"] for u in insp.get_unique_constraints("telemetry")] == [
                ["device_id", "reading_time"]
            ]
            with pytest.raises(DBAPIError, match="ck_code"), target.begin() as db:
                db.execute(text("INSERT INTO plants (code) VALUES ('')"))
        finally:
            target.dispose()
    finally:
        with make_engine(url).begin() as db:
            db.execute(text(f"DROP SCHEMA {target_schema} CASCADE"))


def test_sandbox_into_sqlite_reports_postgres_checks(pg_with_checks, tmp_path):
    from datafaker.generate.sandbox import create_sandbox, new_sqlite_url

    _, engine, _ = pg_with_checks
    result = create_sandbox(engine, new_sqlite_url(tmp_path / "sb.sqlite"), rows=5, seed=5)
    assert any("CHECK" in n and "PostgreSQL" in n for n in result.skipped)
    assert any("ix_plants_lower" in n for n in result.skipped)
    sb = make_engine(URL.create("sqlite", database=str(tmp_path / "sb.sqlite")))
    try:
        assert "ix_telemetry_time" in {i["name"] for i in inspect(sb).get_indexes("telemetry")}
    finally:
        sb.dispose()


def test_stream_continues_after_timestamptz_history(pg):
    from datafaker.generate.stream import StreamJob, run_stream

    _, engine, _ = pg
    fill(engine, "plants", 2)
    fill(engine, "devices", 4)
    fill(engine, "telemetry", 50)
    with engine.connect() as db:
        before = db.execute(text("SELECT max(reading_time) FROM telemetry")).scalar()
    info = describe_table(engine, "telemetry")
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=2, locale="en_US")
    job = StreamJob("j", "c", "telemetry", rows_per_tick=5, interval=0.1, started_at=None)
    run_stream(engine, info, gen, job, max_ticks=2)
    assert job.status == "stopped", job.error
    with engine.connect() as db:
        times = (
            db.execute(
                text("SELECT reading_time FROM telemetry WHERE reading_time > :t ORDER BY id"),
                {"t": before},
            )
            .scalars()
            .all()
        )
    assert len(times) == 10 and times == sorted(times)


def test_rows_per_parent_counts_rows_in_the_table(pg):
    _, engine, _ = pg
    check_rows_per_parent(engine, "plants", "devices")
