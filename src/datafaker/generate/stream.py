"""Streaming mode: keep inserting a few rows every few seconds, like a live data source."""

from __future__ import annotations

import contextlib
import datetime as dt
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, func, select

from datafaker.db.introspect import TableInfo
from datafaker.generate.generator import STATEFUL, RowGenerator
from datafaker.generate.runner import insert_rows, reflect
from datafaker.generate.sinks import Sink

MAX_STREAMS = 20
MIN_INTERVAL = 0.1
MAX_ROWS_PER_TICK = 10_000
# Rows read from the end of the table to find where each sensor signal left off.
RESUME_SAMPLE = 5_000


class StreamError(ValueError):
    pass


@dataclass
class StreamJob:
    id: str
    connection_id: str
    table: str
    rows_per_tick: int
    interval: float
    started_at: dt.datetime
    inserted: int = 0
    ticks: int = 0
    status: str = "running"  # running, stopped, failed
    # Where rows go when not into the table: a Kafka or MQTT URL without its password.
    target: str | None = None
    error: str | None = None
    last_tick_at: dt.datetime | None = None
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "table": self.table,
            "target": self.target,
            "rows_per_tick": self.rows_per_tick,
            "interval": self.interval,
            "inserted": self.inserted,
            "ticks": self.ticks,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "last_tick_at": self.last_tick_at.isoformat(timespec="seconds")
            if self.last_tick_at
            else None,
        }


def resume_from_table(engine: Engine, info: TableInfo, generator: RowGenerator) -> None:
    """Continue the table's data instead of starting over.

    Time series columns go on after their latest value; random walks, counters and machine
    states after their last value, per group with ``group_by``. The latest rows are the ones
    with the highest time series value or, without one, the highest single-column primary key.
    """
    generator.continuous = True
    table = reflect(engine, info.name)
    series = [p.column.name for p in generator.plans if p.strategy == "timeseries"]
    walks = [p for p in generator.plans if p.strategy in STATEFUL]
    order = series[0] if series else (info.primary_key[0] if len(info.primary_key) == 1 else None)
    with engine.connect() as db:
        for name in series:
            latest = db.execute(select(func.max(table.c[name]))).scalar()
            if latest is not None:
                generator.last_time[name] = _naive(latest, generator)
        if not walks or order is None:
            return
        groups = {generator.group_column(p) for p in walks} - {""}
        wanted = sorted({p.column.name for p in walks} | groups)
        query = (
            select(*(table.c[c] for c in wanted))
            .where(table.c[order].is_not(None))
            .order_by(table.c[order].desc())
            .limit(RESUME_SAMPLE)
        )
        found: dict[Any, Any] = {}
        for row in db.execute(query).mappings():
            for plan in walks:
                name, group = plan.column.name, generator.group_column(plan)
                key = generator.walk_key(name, row[group]) if group else name
                if key not in found and row[name] is not None:
                    value = row[name]
                    found[key] = value if plan.strategy == "state" else float(value)
    generator._state.update(found)


def _naive(value: Any, generator: RowGenerator) -> dt.datetime:
    """A stored time as a naive datetime in the generator's zone."""
    if not isinstance(value, dt.datetime):
        value = dt.datetime.combine(value, dt.time())
    if value.tzinfo is not None:
        value = value.astimezone(generator.tz).replace(tzinfo=None)
    return value


def run_stream(
    engine: Engine,
    info: TableInfo,
    generator: RowGenerator,
    job: StreamJob,
    *,
    max_ticks: int | None = None,
    sink: Sink | None = None,
) -> None:
    """Blocking loop: write one batch per tick until stopped, failed or ``max_ticks``.

    Rows go into the table or, with a ``sink``, to Kafka or MQTT; the table is then only
    read, to continue its data.
    """
    try:
        if sink is not None:
            sink.open(generator.columns)
        resume_from_table(engine, info, generator)
        while not job._stop.is_set():
            # Time series columns reach "now" on every tick, so data looks live.
            generator.now = generator.current_time()
            if sink is None:
                job.inserted += insert_rows(engine, info, generator, job.rows_per_tick).inserted
            else:
                job.inserted += sink.send(generator.rows(job.rows_per_tick))
            job.ticks += 1
            job.last_tick_at = dt.datetime.now().replace(microsecond=0)
            if max_ticks is not None and job.ticks >= max_ticks:
                break
            if job._stop.wait(job.interval):
                break
        if job.status == "running":
            job.status = "stopped"
    except Exception as exc:  # noqa: BLE001 - reported to the user, the thread must not die silently
        job.status = "failed"
        job.error = str(getattr(exc, "orig", None) or exc)
    finally:
        if sink is not None:
            # The stream's own outcome is what counts, not a failing disconnect.
            with contextlib.suppress(Exception):
                sink.close()


class StreamManager:
    """Owns the background streaming threads of the running app."""

    def __init__(self) -> None:
        self._jobs: dict[str, StreamJob] = {}
        self._lock = threading.Lock()

    def start(
        self,
        *,
        connection_id: str,
        engine: Engine,
        info: TableInfo,
        generator: RowGenerator,
        rows_per_tick: int,
        interval: float,
        sink: Sink | None = None,
    ) -> StreamJob:
        if not 1 <= rows_per_tick <= MAX_ROWS_PER_TICK:
            raise StreamError(f"Rows per tick must be between 1 and {MAX_ROWS_PER_TICK:,}.")
        if interval < MIN_INTERVAL:
            raise StreamError(f"Interval must be at least {MIN_INTERVAL} seconds.")
        if not generator.columns:
            raise StreamError("Every column is left to the database: nothing to generate.")
        with self._lock:
            running = [j for j in self._jobs.values() if j.status == "running"]
            if len(running) >= MAX_STREAMS:
                raise StreamError(f"At most {MAX_STREAMS} streams can run at the same time.")
            job = StreamJob(
                id=secrets.token_urlsafe(8),
                connection_id=connection_id,
                table=info.name,
                rows_per_tick=rows_per_tick,
                interval=interval,
                started_at=dt.datetime.now().replace(microsecond=0),
                target=sink.target.label if sink is not None else None,
            )
            self._jobs[job.id] = job
        job._thread = threading.Thread(
            target=run_stream,
            args=(engine, info, generator, job),
            kwargs={"sink": sink},
            name=f"datafaker-stream-{info.name}",
            daemon=True,
        )
        job._thread.start()
        return job

    def stop(self, job_id: str, *, connection_id: str | None = None) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or (connection_id is not None and job.connection_id != connection_id):
            return False
        job._stop.set()
        if job._thread is not None:
            job._thread.join(timeout=5)
        return True

    def stop_for_connection(self, connection_id: str | None) -> None:
        if not connection_id:
            return
        for job in self.jobs(connection_id):
            self.stop(job.id)

    def jobs(self, connection_id: str | None) -> list[StreamJob]:
        with self._lock:
            return [j for j in self._jobs.values() if j.connection_id == connection_id]

    def clear_finished(self, connection_id: str) -> None:
        with self._lock:
            for job_id in [
                j.id
                for j in self._jobs.values()
                if j.connection_id == connection_id and j.status != "running"
            ]:
                del self._jobs[job_id]
