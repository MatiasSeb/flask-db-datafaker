"""Supported database engines and how to build a SQLAlchemy URL for each one."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from sqlalchemy import URL, Engine, create_engine


class EngineKind(StrEnum):
    MYSQL = "mysql"
    POSTGRESQL = "postgresql"
    ORACLE = "oracle"
    MSSQL = "mssql"
    SQLITE = "sqlite"


@dataclass(frozen=True)
class EngineSpec:
    kind: EngineKind
    label: str
    drivername: str
    default_port: int | None
    extra: str | None  # pip extra that installs the driver


ENGINES: dict[EngineKind, EngineSpec] = {
    EngineKind.MYSQL: EngineSpec(
        EngineKind.MYSQL, "MySQL / MariaDB", "mysql+pymysql", 3306, "mysql"
    ),
    EngineKind.POSTGRESQL: EngineSpec(
        EngineKind.POSTGRESQL, "PostgreSQL", "postgresql+psycopg", 5432, "postgres"
    ),
    EngineKind.ORACLE: EngineSpec(EngineKind.ORACLE, "Oracle", "oracle+oracledb", 1521, "oracle"),
    EngineKind.MSSQL: EngineSpec(EngineKind.MSSQL, "SQL Server", "mssql+pyodbc", 1433, "mssql"),
    EngineKind.SQLITE: EngineSpec(EngineKind.SQLITE, "SQLite", "sqlite", None, None),
}

DEFAULT_MSSQL_DRIVER = "ODBC Driver 18 for SQL Server"


@dataclass(frozen=True)
class ServerCredentials:
    """Connection details for a networked database server."""

    host: str
    port: int | None
    username: str
    password: str
    database: str
    odbc_driver: str = DEFAULT_MSSQL_DRIVER
    trust_server_certificate: bool = True


def build_server_url(kind: EngineKind, creds: ServerCredentials) -> URL:
    """Build a URL for a networked engine.

    ``URL.create`` escapes every part, so passwords with ``@``, ``:`` or ``/`` work.
    """
    if kind is EngineKind.SQLITE:
        raise ValueError("SQLite is file based: use build_sqlite_url().")
    spec = ENGINES[kind]
    port = creds.port or spec.default_port
    query: dict[str, str] = {}
    database: str | None = creds.database

    if kind is EngineKind.ORACLE:
        # For Oracle the "database" field is the service name (e.g. FREEPDB1, XEPDB1).
        query["service_name"] = creds.database
        database = None
    elif kind is EngineKind.MSSQL:
        query["driver"] = creds.odbc_driver
        if creds.trust_server_certificate:
            query["TrustServerCertificate"] = "yes"

    return URL.create(
        spec.drivername,
        username=creds.username,
        password=creds.password,
        host=creds.host,
        port=port,
        database=database,
        query=query,
    )


def build_sqlite_url(path: str | Path) -> URL:
    """Build a URL for an existing SQLite file. Never creates a new file."""
    file = Path(path).expanduser().resolve()
    if not file.is_file():
        raise FileNotFoundError(f"SQLite file not found: {file}")
    return URL.create("sqlite", database=str(file))


def make_engine(url: URL, connect_timeout: int = 5) -> Engine:
    connect_args: dict[str, object] = {}
    backend = url.get_backend_name()
    if backend in {"mysql", "postgresql"}:
        connect_args["connect_timeout"] = connect_timeout
    elif backend == "mssql":
        connect_args["timeout"] = connect_timeout
    elif backend == "oracle":
        connect_args["tcp_connect_timeout"] = connect_timeout
    return create_engine(url, pool_pre_ping=True, connect_args=connect_args)
