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


@pytest.fixture
def plant(tmp_path):
    import sqlite3

    path = tmp_path / "plant.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE maquinas (id INTEGER PRIMARY KEY, nombre VARCHAR(20));
        INSERT INTO maquinas (nombre) VALUES ('a'), ('b'), ('c');
        CREATE TABLE lecturas (
            id INTEGER PRIMARY KEY,
            maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
            fecha DATETIME NOT NULL,
            rpm INTEGER
        );
        """
    )
    con.close()
    return make_engine(build_sqlite_url(path))


def lecturas_generator(engine, seed):
    from datafaker.generate.strategies import default_params

    info = describe_table(engine, "lecturas")
    plans = []
    for c in info.columns:
        p = suggest(c)
        if c.name == "fecha":
            p.strategy, p.params = "timeseries", {"interval": 5}
        if c.name == "rpm":
            params = default_params("walk") | {"min": 0, "max": 1800, "step": 20, "decimals": 0}
            p.strategy, p.params = "walk", params | {"group_by": "maquina_id"}
        plans.append(p)
    return info, build_generator(engine, info, plans, seed=seed, locale="en_US")


def rows_of(engine):
    from sqlalchemy import text

    with engine.connect() as db:
        return db.execute(text("SELECT id, maquina_id, fecha, rpm FROM lecturas ORDER BY id")).all()


def test_stream_continues_each_group_and_time_moves_forward(plant):
    from datafaker.generate.stream import StreamJob, run_stream

    info, gen = lecturas_generator(plant, seed=1)
    insert_rows(plant, info, gen, 60)
    history = rows_of(plant)
    last_rpm = {}
    for _, machine, _, rpm in history:
        last_rpm[machine] = rpm
    last_time = max(r[2] for r in history)

    # A new stream starts with a fresh generator, like a new `datafaker stream` run.
    info, gen = lecturas_generator(plant, seed=1)
    job = StreamJob("j", "c", "lecturas", rows_per_tick=6, interval=0.1, started_at=None)
    run_stream(plant, info, gen, job, max_ticks=3)
    assert job.status == "stopped" and job.inserted == 18

    new = rows_of(plant)[len(history) :]
    times = [r[2] for r in new]
    assert times[0] > last_time
    assert times == sorted(times) and len(set(times)) == len(times)
    seen = set()
    for _, machine, _, rpm in new:
        if machine not in seen:  # first new reading of each machine continues its last one
            assert abs(rpm - last_rpm[machine]) <= 20 + 1
            seen.add(machine)


def test_stream_continues_counters_and_machine_states(plant):
    from sqlalchemy import text

    from datafaker.generate.strategies import default_params
    from datafaker.generate.stream import StreamJob, run_stream

    with plant.begin() as db:
        db.execute(text("ALTER TABLE lecturas ADD COLUMN kwh REAL"))
        db.execute(text("ALTER TABLE lecturas ADD COLUMN estado VARCHAR(20)"))

    def generator(seed):
        info, gen = lecturas_generator(plant, seed)
        for p in gen.plans:
            if p.column.name == "kwh":
                p.strategy = "counter"
                p.params = default_params("counter") | {"group_by": "maquina_id"}
            if p.column.name == "estado":
                p.strategy = "state"
                p.params = default_params("state") | {
                    "values": "running,fault",
                    "avg_rows": 1000,  # never changes within the test
                    "group_by": "maquina_id",
                }
        return info, gen

    info, gen = generator(seed=1)
    insert_rows(plant, info, gen, 60)
    with plant.connect() as db:
        before = db.execute(text("SELECT maquina_id, kwh, estado FROM lecturas ORDER BY id")).all()
    last = {m: (kwh, estado) for m, kwh, estado in before}

    info, gen = generator(seed=99)  # another seed: values must still continue the table
    job = StreamJob("j", "c", "lecturas", rows_per_tick=6, interval=0.1, started_at=None)
    run_stream(plant, info, gen, job, max_ticks=2)
    with plant.connect() as db:
        rows = db.execute(text("SELECT maquina_id, kwh, estado FROM lecturas ORDER BY id")).all()
    for machine, kwh, estado in rows[len(before) :]:
        assert kwh >= last[machine][0]  # meters never go back
        assert estado == last[machine][1]  # the state goes on
        last[machine] = (kwh, estado)
