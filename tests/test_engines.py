import pytest

from datafaker.db.engines import (
    EngineKind,
    ServerCredentials,
    build_server_url,
    build_sqlite_url,
)


def creds(**kw):
    base = dict(host="db", port=None, username="u", password="p@ss:w/rd", database="app")
    base.update(kw)
    return ServerCredentials(**base)


@pytest.mark.parametrize(
    ("kind", "driver", "port"),
    [
        (EngineKind.MYSQL, "mysql+pymysql", 3306),
        (EngineKind.POSTGRESQL, "postgresql+psycopg", 5432),
        (EngineKind.ORACLE, "oracle+oracledb", 1521),
        (EngineKind.MSSQL, "mssql+pyodbc", 1433),
    ],
)
def test_each_engine_gets_its_own_driver_and_default_port(kind, driver, port):
    url = build_server_url(kind, creds())
    assert url.drivername == driver
    assert url.port == port


def test_password_with_special_characters_round_trips():
    url = build_server_url(EngineKind.POSTGRESQL, creds())
    assert url.password == "p@ss:w/rd"
    rendered = url.render_as_string(hide_password=False)
    assert "p%40ss%3Aw%2Frd" in rendered


def test_oracle_uses_service_name():
    url = build_server_url(EngineKind.ORACLE, creds(database="FREEPDB1"))
    assert url.database is None
    assert url.query["service_name"] == "FREEPDB1"


def test_mssql_passes_odbc_driver():
    url = build_server_url(EngineKind.MSSQL, creds())
    assert url.query["driver"] == "ODBC Driver 18 for SQL Server"
    assert url.query["TrustServerCertificate"] == "yes"


def test_sqlite_rejected_for_server_url():
    with pytest.raises(ValueError):
        build_server_url(EngineKind.SQLITE, creds())


def test_sqlite_requires_existing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_sqlite_url(tmp_path / "missing.db")
    assert not (tmp_path / "missing.db").exists()
