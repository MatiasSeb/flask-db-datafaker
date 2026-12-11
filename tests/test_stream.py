import time

import pytest

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import build_generator, insert_rows
from datafaker.generate.stream import StreamError, StreamManager


def generator_for(engine, table):
    info = describe_table(engine, table)
    return info, build_generator(
        engine, info, [suggest(c) for c in info.columns], seed=1, locale="en_US"
    )


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_stream_inserts_until_stopped(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info, gen = generator_for(engine, "machines")
    insert_rows(engine, info, gen, 5)
    info, gen = generator_for(engine, "readings")
    manager = StreamManager()
    job = manager.start(
        connection_id="c1", engine=engine, info=info, generator=gen, rows_per_tick=2, interval=0.1
    )
    assert wait_for(lambda: job.ticks >= 3)
    assert manager.stop(job.id, connection_id="c1")
    assert job.status == "stopped"
    inserted = job.inserted
    time.sleep(0.3)
    assert job.inserted == inserted == job.ticks * 2


def test_stream_failure_is_reported(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info, gen = generator_for(engine, "machines")
    gen.plans[0].strategy = "null"  # name NOT NULL
    job = StreamManager().start(
        connection_id="c1", engine=engine, info=info, generator=gen, rows_per_tick=1, interval=0.1
    )
    assert wait_for(lambda: job.status == "failed")
    assert "NOT NULL" in job.error


def test_other_connection_cannot_stop_a_stream(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info, gen = generator_for(engine, "machines")
    manager = StreamManager()
    job = manager.start(
        connection_id="c1", engine=engine, info=info, generator=gen, rows_per_tick=1, interval=0.5
    )
    assert not manager.stop(job.id, connection_id="c2")
    manager.stop_for_connection("c1")
    assert job.status == "stopped"
    manager.clear_finished("c1")
    assert manager.jobs("c1") == []


@pytest.mark.parametrize(("rows", "interval"), [(0, 1), (1, 0.01)])
def test_limits(sqlite_db, rows, interval):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info, gen = generator_for(engine, "machines")
    with pytest.raises(StreamError):
        StreamManager().start(
            connection_id="c",
            engine=engine,
            info=info,
            generator=gen,
            rows_per_tick=rows,
            interval=interval,
        )
