"""Supported database engines and how to build a SQLAlchemy URL for each one."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event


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


def build_sqlite_url(path: str | Path, *, read_only: bool = False) -> URL:
    """Build a URL for an existing SQLite file. Never creates a new file."""
    file = Path(path).expanduser().resolve()
    if not file.is_file():
        raise FileNotFoundError(f"SQLite file not found: {file}")
    if read_only:
        # SQLite enforces this itself: any write fails with "attempt to write a readonly database".
        return URL.create(
            "sqlite", database=f"file:{file.as_posix()}", query={"mode": "ro", "uri": "true"}
        )
    return URL.create("sqlite", database=str(file))


# Session statements that make the database itself refuse writes, where the engine has one.
READ_ONLY_SESSION_SQL = {
    "postgresql": "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",
    "mysql": "SET SESSION TRANSACTION READ ONLY",
    "mariadb": "SET SESSION TRANSACTION READ ONLY",
}
# Oracle has no session-wide switch, but each transaction can be opened read-only: any INSERT,
# UPDATE, DELETE or SELECT ... FOR UPDATE then fails with ORA-01456.
# SQL Server has neither, so there the app refuses writes itself.
READ_ONLY_TRANSACTION_SQL = {
    "oracle": "SET TRANSACTION READ ONLY",
}


def database_enforces_read_only(url: URL) -> bool:
    backend = url.get_backend_name()
    return (
        backend in READ_ONLY_SESSION_SQL
        or backend in READ_ONLY_TRANSACTION_SQL
        or (backend == "sqlite" and url.query.get("mode") == "ro")
    )


def make_engine(url: URL, connect_timeout: int = 5, *, read_only: bool = False) -> Engine:
    connect_args: dict[str, object] = {}
    backend = url.get_backend_name()
    if backend in {"mysql", "postgresql"}:
        connect_args["connect_timeout"] = connect_timeout
    elif backend == "mssql":
        connect_args["timeout"] = connect_timeout
    elif backend == "oracle":
        connect_args["tcp_connect_timeout"] = connect_timeout
    engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args)
    statement = READ_ONLY_SESSION_SQL.get(backend)
    if read_only and statement:

        @event.listens_for(engine, "connect")
        def _set_read_only(dbapi_conn, _record) -> None:
            autocommit = getattr(dbapi_conn, "autocommit", None)
            if backend == "postgresql" and autocommit is False:
                dbapi_conn.autocommit = True  # SET SESSION must not be left inside a transaction
                try:
                    with dbapi_conn.cursor() as cur:
                        cur.execute(statement)
                finally:
                    dbapi_conn.autocommit = False
                return
            cur = dbapi_conn.cursor()
            try:
                cur.execute(statement)
            finally:
                cur.close()

    per_transaction = READ_ONLY_TRANSACTION_SQL.get(backend)
    if read_only and per_transaction:

        @event.listens_for(engine, "begin")
        def _begin_read_only(conn) -> None:
            # Must be the first statement of every transaction; SQLAlchemy begins one per
            # connect()/begin() block, and commit or rollback ends it.
            conn.exec_driver_sql(per_transaction)

    return engine
