"""In-memory store of open connections, keyed by an opaque id kept in the session.

Credentials and engines stay in the server process; the browser only ever holds the id.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass

from sqlalchemy import Engine


@dataclass
class Connection:
    id: str
    label: str
    engine: Engine
    read_only: bool = False


class ConnectionRegistry:
    def __init__(self) -> None:
        self._items: dict[str, Connection] = {}
        self._lock = threading.Lock()

    def add(self, engine: Engine, label: str, *, read_only: bool = False) -> Connection:
        conn = Connection(
            id=secrets.token_urlsafe(16), label=label, engine=engine, read_only=read_only
        )
        with self._lock:
            self._items[conn.id] = conn
        return conn

    def get(self, conn_id: str | None) -> Connection | None:
        if not conn_id:
            return None
        with self._lock:
            return self._items.get(conn_id)

    def remove(self, conn_id: str | None) -> None:
        if not conn_id:
            return
        with self._lock:
            conn = self._items.pop(conn_id, None)
        if conn is not None:
            conn.engine.dispose()
