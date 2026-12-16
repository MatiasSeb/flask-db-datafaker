import pytest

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


def _connect(client, sqlite_db):
    client.post("/connect/sqlite", data={"path": str(sqlite_db)})


def test_table_page_shows_suggestions(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.get("/tables/readings")
    assert b"Sensor signal (random walk)" in res.data  # temperature / rpm
    assert b"Existing value from the referenced table" in res.data


def test_preview_does_not_write(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.post("/tables/machines", data={"rows": "25", "locale": "es_CL", "preview": "1"})
    assert res.status_code == 200
    assert b"Preview" in res.data and b"Nothing has been written yet" in res.data
    assert b"0 rows today" in res.data


def test_insert_then_child_table(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.post("/tables/machines", data={"rows": "30", "locale": "en_US", "insert": "1"})
    assert res.status_code == 302
    res = client.get(res.headers["Location"])
    assert b"Inserted 30 rows into machines" in res.data
    assert b"30 rows today" in res.data

    res = client.post(
        "/tables/readings", data={"rows": "200", "locale": "en_US", "seed": "3", "insert": "1"}
    )
    assert res.status_code == 302


def test_custom_strategy_and_params(client, sqlite_db):
    _connect(client, sqlite_db)
    # machines columns: id, name, installed_at
    data = {
        "rows": "5",
        "locale": "en_US",
        "preview": "1",
        "c1-strategy": "choice",
        "c1-values": "press-01,lathe-02",
        "c2-strategy": "null",
    }
    res = client.post("/tables/machines", data=data)
    assert b"press-01" in res.data or b"lathe-02" in res.data


def test_invalid_param_is_shown_next_to_column(client, sqlite_db):
    _connect(client, sqlite_db)
    data = {
        "rows": "5",
        "locale": "en_US",
        "preview": "1",
        "c0-strategy": "sequence",
        "c0-start": "abc",
    }
    res = client.post("/tables/machines", data=data)
    assert b"Start must be a whole number." in res.data
    assert b"Nothing has been written yet" not in res.data


def test_strategy_not_allowed_for_type(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.post(
        "/tables/machines",
        data={"rows": "5", "locale": "en_US", "preview": "1", "c2-strategy": "sequence"},
    )
    assert b"does not fit the column type" in res.data


def test_child_before_parent_shows_message(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.post("/tables/readings", data={"rows": "5", "locale": "en_US", "insert": "1"})
    assert res.status_code == 200
    assert b"Fill that table first" in res.data


def test_stream_from_web(client, sqlite_db):
    import time

    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "insert": "1"})
    res = client.post(
        "/tables/readings",
        data={"rows": "100", "locale": "en_US", "tick_rows": "3", "interval": "0.1", "stream": "1"},
    )
    assert res.status_code == 302 and res.headers["Location"].endswith("/streams")
    page = client.get("/streams")
    assert b"readings" in page.data and b"running" in page.data
    time.sleep(0.35)
    jobs = client.get("/streams.json").get_json()
    assert jobs[0]["status"] == "running" and jobs[0]["inserted"] >= 3

    client.post(f"/streams/{jobs[0]['id']}/stop")
    assert client.get("/streams.json").get_json()[0]["status"] == "stopped"
    client.post("/streams/clear")
    assert client.get("/streams.json").get_json() == []


def test_disconnect_stops_streams(client, sqlite_db, app):
    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "insert": "1"})
    client.post(
        "/tables/readings",
        data={"rows": "1", "locale": "en_US", "tick_rows": "1", "interval": "5", "stream": "1"},
    )
    manager = app.extensions["datafaker.streams"]
    (job,) = [j for jobs in [manager._jobs.values()] for j in jobs]
    client.post("/disconnect")
    assert job.status == "stopped"


def test_stop_unknown_stream_is_404(client, sqlite_db):
    _connect(client, sqlite_db)
    assert client.post("/streams/nope/stop").status_code == 404


def test_read_only_connection_hides_writes_and_exports(client, sqlite_db):
    before = sqlite_db.read_bytes()
    res = client.post("/connect/sqlite", data={"path": str(sqlite_db), "read_only": "y"})
    assert res.status_code == 302
    page = client.get("/tables/machines")
    assert b"read-only" in page.data
    assert b"Insert rows" not in page.data
    # Streams to Kafka or MQTT only read the table, so they stay available.
    assert b"Start streaming" in page.data and b"Send to" in page.data

    res = client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "insert": "1"})
    assert b"This connection is read-only" in res.data
    res = client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "stream": "1"})
    assert b"This connection is read-only" in res.data

    res = client.post(
        "/tables/machines",
        data={"rows": "5", "locale": "en_US", "fmt": "json", "export": "1"},
    )
    assert res.status_code == 200
    assert res.headers["Content-Disposition"].startswith("attachment; filename=machines.json")
    assert sqlite_db.read_bytes() == before


def test_export_page(client, sqlite_db):
    _connect(client, sqlite_db)
    page = client.get("/export")
    assert b"machines" in page.data and b"readings" in page.data
    res = client.post(
        "/export",
        data={
            "table": ["machines", "readings"],
            "rows-machines": "3",
            "rows-readings": "12",
            "fmt": "sqlite",
            "locale": "es_CL",
        },
    )
    assert res.status_code == 200
    assert res.headers["Content-Disposition"].endswith("dataset.sqlite")
    assert res.data.startswith(b"SQLite format 3")

    res = client.post("/export", data={"fmt": "csv", "locale": "en_US"})
    assert b"Choose at least one table." in res.data


def test_sandbox_page_creates_and_switches(client, sqlite_db, tmp_path):
    before = sqlite_db.read_bytes()
    client.post("/connect/sqlite", data={"path": str(sqlite_db), "read_only": "y"})
    assert b"machines" in client.get("/sandbox").data
    target = tmp_path / "sb.sqlite"
    res = client.post(
        "/sandbox",
        data={
            "table": ["machines", "readings"],
            "path": str(target),
            "rows": "15",
            "locale": "en_US",
            "switch": "y",
        },
    )
    assert res.status_code == 302 and res.headers["Location"].endswith("/tables")
    page = client.get("/tables")
    assert b"sandbox" in page.data and b"read-only" not in page.data
    assert target.exists() and sqlite_db.read_bytes() == before

    # the sandbox connection is writable
    res = client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "insert": "1"})
    assert res.status_code == 302


def test_sandbox_page_needs_a_table(client, sqlite_db, tmp_path):
    _connect(client, sqlite_db)
    res = client.post(
        "/sandbox", data={"path": str(tmp_path / "x.sqlite"), "rows": "5", "locale": "en_US"}
    )
    assert b"Choose at least one table." in res.data


def test_download_plan_keeps_the_page_settings(client, sqlite_db):
    import tomllib

    _connect(client, sqlite_db)
    data = {
        "rows": "40",
        "seed": "9",
        "locale": "es_CL",
        "download_plan": "1",
        "c1-strategy": "choice",
        "c1-values": "press-01,lathe-02",
        "c2-null_pct": "15",
    }
    res = client.post("/tables/machines", data=data)
    assert res.status_code == 200
    assert "machines.plan.toml" in res.headers["Content-Disposition"]
    plan = tomllib.loads(res.data.decode())
    assert (plan["seed"], plan["locale"]) == (9, "es_CL")
    table = plan["tables"]["machines"]
    assert table["rows"] == 40
    assert table["columns"]["name"] == {"strategy": "choice", "values": "press-01,lathe-02"}
    assert table["columns"]["installed_at"]["null_pct"] == 15


def test_download_plan_refuses_invalid_settings(client, sqlite_db):
    _connect(client, sqlite_db)
    data = {"rows": "5", "locale": "en_US", "download_plan": "1", "c0-strategy": "sequence"}
    data["c0-start"] = "abc"
    res = client.post("/tables/machines", data=data)
    assert res.headers["Content-Type"].startswith("text/html")
    assert b"Start must be a whole number." in res.data


def _upload(client, table, content, name="plan.toml"):
    import io

    data = {
        "rows": "100",
        "locale": "en_US",
        "load_plan": "1",
        "plan_file": (io.BytesIO(content), name),
    }
    return client.post(f"/tables/{table}", data=data, content_type="multipart/form-data")


def test_load_plan_fills_the_page(client, sqlite_db):
    _connect(client, sqlite_db)
    content = b"""
seed = 4
locale = "es_CL"

[tables.machines]
rows = 12

[tables.machines.columns.name]
strategy = "choice"
values = ["press-01", "lathe-02"]
"""
    res = _upload(client, "machines", content)
    assert res.status_code == 200
    assert b"Loaded the settings for machines from plan.toml" in res.data
    assert b'value="press-01,lathe-02"' in res.data
    assert b'value="12"' in res.data and b'value="4"' in res.data
    assert b'<option selected value="es_CL">' in res.data or b'value="es_CL" selected' in res.data
    # the loaded settings are now the page's settings: preview uses them
    data = {"rows": "12", "locale": "es_CL", "preview": "1"}
    data.update({"c1-strategy": "choice", "c1-values": "press-01,lathe-02"})
    res = client.post("/tables/machines", data=data)
    assert b"press-01" in res.data or b"lathe-02" in res.data


def test_download_then_load_round_trips(client, sqlite_db):
    _connect(client, sqlite_db)
    data = {"rows": "7", "locale": "en_US", "download_plan": "1", "c2-strategy": "null"}
    downloaded = client.post("/tables/machines", data=data).data
    res = _upload(client, "machines", downloaded, name="machines.plan.toml")
    assert b"Loaded the settings for machines" in res.data
    assert b'<option value="null" selected>' in res.data


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"[tables\n", b"not valid TOML"),
        (b"\xff\xfe", b"not a UTF-8 text file"),
        (b'[tables.machines.columns.nope]\nstrategy = "null"\n', b"has no column nope"),
        (b'[tables.machines.columns.name]\nstrategy = "sequence"\n', b"does not fit"),
        (b"[tables.readings]\nrows = 5\n", b"has no settings for machines"),
    ],
)
def test_load_plan_errors_keep_the_page(client, sqlite_db, content, message):
    _connect(client, sqlite_db)
    res = _upload(client, "machines", content)
    assert res.status_code == 200
    assert message in res.data
    assert b"Loaded the settings" not in res.data


def test_load_plan_without_file(client, sqlite_db):
    _connect(client, sqlite_db)
    res = client.post("/tables/machines", data={"rows": "5", "locale": "en_US", "load_plan": "1"})
    assert b"Choose a plan file to load." in res.data


def test_load_plan_rejects_big_files(client, sqlite_db):
    _connect(client, sqlite_db)
    res = _upload(client, "machines", b"#" * (300 * 1024))
    assert b"too big" in res.data


def test_read_only_connection_can_still_save_and_load_plans(client, sqlite_db):
    client.post("/connect/sqlite", data={"path": str(sqlite_db), "read_only": "y"})
    res = client.get("/tables/machines")
    assert b"Download plan" in res.data and b"Load plan" in res.data


def test_walk_group_by_from_the_table_page(client, sqlite_db):
    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "3", "locale": "en_US", "insert": "1"})
    res = client.get("/tables/readings")
    assert b"Separate signal per (column)" in res.data
    # readings: id, machine_id, temperature, rpm
    data = {"rows": "30", "locale": "en_US", "preview": "1", "c2-strategy": "walk"}
    res = client.post("/tables/readings", data=data | {"c2-group_by": "machine_id"})
    assert b"Nothing has been written yet" in res.data
    res = client.post("/tables/readings", data=data | {"c2-group_by": "plant"})
    assert b"per plant" in res.data


@pytest.mark.parametrize(
    ("strategy", "fields", "label"),
    [
        ("counter", {"c3-max_increase": "4"}, b"Max increase per row"),
        ("cycle", {"c2-shape": "daylight"}, b"Peak at hour"),
        ("normal", {"c2-spike_pct": "5"}, b"% rows out of spec"),
        ("state", {"c3-values": "1:80,0:20", "c3-group_by": "machine_id"}, b"Average rows"),
    ],
)
def test_industrial_profiles_from_the_table_page(client, sqlite_db, strategy, fields, label):
    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "3", "locale": "en_US", "insert": "1"})
    # readings: id, machine_id, temperature (c2), rpm (c3)
    column = "c3" if strategy in {"counter", "state"} else "c2"
    data = {"rows": "20", "locale": "en_US", "preview": "1", f"{column}-strategy": strategy}
    res = client.post("/tables/readings", data=data | fields)
    assert label in res.data
    assert b"Nothing has been written yet" in res.data


def test_correlated_column_from_the_table_page(client, sqlite_db):
    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "3", "locale": "en_US", "insert": "1"})
    # readings: id, machine_id, temperature (c2), rpm (c3)
    data = {"rows": "20", "locale": "en_US", "preview": "1", "c3-strategy": "correlated"}
    res = client.post("/tables/readings", data=data)
    assert b"Choose the column it follows." in res.data
    assert b'<option value="temperature">temperature</option>' in res.data
    res = client.post(
        "/tables/readings", data=data | {"c3-source": "temperature", "c3-factor": "10"}
    )
    assert b"Nothing has been written yet" in res.data
    assert b'<option value="temperature" selected>temperature</option>' in res.data


def test_rows_per_parent_from_the_table_page(client, sqlite_db):
    _connect(client, sqlite_db)
    client.post("/tables/machines", data={"rows": "4", "locale": "en_US", "insert": "1"})
    res = client.get("/tables/readings")
    assert b"Rows per parent" in res.data and b"80/20 (Pareto)" in res.data
    # readings: id, machine_id (c1), temperature, rpm
    data = {"rows": "20", "locale": "en_US", "c1-strategy": "foreign_key"}
    res = client.post("/tables/readings", data=data | {"preview": "1", "c1-distribution": "zipf"})
    assert b"Nothing has been written yet" in res.data
    res = client.post("/tables/readings", data=data | {"preview": "1", "c1-max_per_parent": "2"})
    assert b"max per parent" in res.data
    res = client.post("/tables/readings", data=data | {"preview": "1", "c1-parents_pct": "0"})
    assert b"% of parents" in res.data
