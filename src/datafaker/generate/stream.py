"""Streaming mode: keep inserting a few rows every few seconds, like a live data source."""

from __future__ import annotations

import datetime as dt
import secrets
import threading
from dataclasses import dataclass, field

from sqlalchemy import Engine

from datafaker.db.introspect import TableInfo
from datafaker.generate.generator import RowGenerator
from datafaker.generate.runner import insert_rows

MAX_STREAMS = 20
MIN_INTERVAL = 0.1
MAX_ROWS_PER_TICK = 10_000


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
    error: str | None = None
    last_tick_at: dt.datetime | None = None
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "table": self.table,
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


def run_stream(
    engine: Engine,
    info: TableInfo,
    generator: RowGenerator,
    job: StreamJob,
    *,
    max_ticks: int | None = None,
) -> None:
    """Blocking loop: insert one batch per tick until stopped, failed or ``max_ticks``."""
    try:
        while not job._stop.is_set():
            # Time series columns end "now" on every tick, so data looks live.
            generator.now = dt.datetime.now().replace(microsecond=0)
            result = insert_rows(engine, info, generator, job.rows_per_tick)
            job.inserted += result.inserted
            job.ticks += 1
            job.last_tick_at = generator.now
            if max_ticks is not None and job.ticks >= max_ticks:
                break
            if job._stop.wait(job.interval):
                break
        if job.status == "running":
            job.status = "stopped"
    except Exception as exc:  # noqa: BLE001 - reported to the user, the thread must not die silently
        job.status = "failed"
        job.error = str(getattr(exc, "orig", None) or exc)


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
            )
            self._jobs[job.id] = job
        job._thread = threading.Thread(
            target=run_stream,
            args=(engine, info, generator, job),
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
