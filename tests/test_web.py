from datafaker.__main__ import main


def test_index_lists_engines(client):
    res = client.get("/")
    assert res.status_code == 200
    for label in (b"MySQL", b"PostgreSQL", b"Oracle", b"SQL Server", b"SQLite"):
        assert label in res.data


def test_unknown_engine_is_404(client):
    assert client.get("/connect/mongodb").status_code == 404


def test_tables_requires_connection(client):
    res = client.get("/tables")
    assert res.status_code == 302
    assert res.headers["Location"].endswith("/")


def test_full_sqlite_flow(client, sqlite_db):
    res = client.post("/connect/sqlite", data={"path": str(sqlite_db)})
    assert res.status_code == 302
    assert res.headers["Location"].endswith("/tables")

    res = client.get("/tables")
    assert b"machines" in res.data and b"readings" in res.data

    res = client.get("/tables/readings")
    assert res.status_code == 200
    assert b"machines.id" in res.data

    assert client.get("/tables/nope").status_code == 404

    res = client.post("/disconnect")
    assert res.status_code == 302
    assert client.get("/tables").status_code == 302


def test_missing_sqlite_file_shows_error(client, tmp_path):
    res = client.post("/connect/sqlite", data={"path": str(tmp_path / "x.db")})
    assert res.status_code == 200
    assert b"SQLite file not found" in res.data


def test_server_form_rejects_bad_host(client):
    res = client.post(
        "/connect/postgresql",
        data={"host": "bad host!", "username": "u", "database": "d"},
    )
    assert res.status_code == 200
    assert b"Enter a hostname or IP address." in res.data


def test_unreachable_server_shows_error(client):
    res = client.post(
        "/connect/postgresql",
        data={"host": "127.0.0.1", "port": "1", "username": "u", "password": "p", "database": "d"},
    )
    assert res.status_code == 200
    assert b"Could not connect" in res.data or b"not installed" in res.data


def test_session_never_contains_credentials(client, sqlite_db):
    client.post("/connect/sqlite", data={"path": str(sqlite_db)})
    with client.session_transaction() as sess:
        assert set(sess.keys()) <= {"connection_id", "_flashes", "csrf_token"}


def test_csrf_enforced_by_default(sqlite_db):
    from datafaker import create_app

    app = create_app({"TESTING": True})
    res = app.test_client().post("/connect/sqlite", data={"path": str(sqlite_db)})
    assert res.status_code == 400


def test_cli_refuses_debug_on_public_host():
    assert main(["--host", "0.0.0.0", "--debug"]) == 2
