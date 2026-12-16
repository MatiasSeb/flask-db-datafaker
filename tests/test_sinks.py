import datetime as dt
import json
import socket
import sqlite3
import time
import uuid
from decimal import Decimal

import pytest

from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table
from datafaker.generate import sinks
from datafaker.generate.heuristics import suggest
from datafaker.generate.planfile import PlanFileError, dump_plan, loads_plan
from datafaker.generate.runner import build_generator, insert_rows
from datafaker.generate.sinks import (
    KafkaSink,
    MqttSink,
    SinkError,
    encode,
    parse_target,
    render_topic,
)
from datafaker.generate.stream import StreamJob, StreamManager, run_stream


class FakeSink:
    """Collects what a stream would publish."""

    instances: list["FakeSink"] = []

    def __init__(self, url):
        self.target = parse_target(url)
        self.rows = []
        self.opened = self.closed = False
        FakeSink.instances.append(self)

    def open(self, columns):
        sinks.check_columns(self.target, columns)
        self.opened = True

    def send(self, rows):
        self.rows += [json.loads(encode(r)) for r in rows]
        return len(rows)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_sink(monkeypatch):
    FakeSink.instances = []
    for module in ("datafaker.__main__", "datafaker.web.routes"):
        monkeypatch.setattr(f"{module}.make_sink", FakeSink)
    return FakeSink.instances


@pytest.fixture
def filled(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    info = describe_table(engine, "machines")
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=1, locale="en_US")
    insert_rows(engine, info, gen, 3)
    return sqlite_db


def readings(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT count(*) FROM readings").fetchone()[0]
    finally:
        con.close()


# -- target URLs -------------------------------------------------------------------------


def test_parse_kafka_target():
    t = parse_target(
        "kafka://me:s%3Acret@b1:9093,b2/telemetry.{machine_id}?key=machine_id&acks=all"
    )
    assert t.kind == "kafka"
    assert t.hosts == [("b1", 9093), ("b2", 9092)]
    assert t.topic == "telemetry.{machine_id}"
    assert (t.username, t.password) == ("me", "s:cret")
    assert t.columns == {"machine_id"}
    assert "cret" not in t.label and t.label.startswith("kafka://me@b1:9093,b2:9092/")
    config = KafkaSink(t).config()
    assert config["bootstrap.servers"] == "b1:9093,b2:9092"
    assert config["acks"] == "all" and "key" not in config
    assert config["sasl.password"] == "s:cret" and config["security.protocol"] == "SASL_PLAINTEXT"


def test_parse_mqtt_target():
    t = parse_target("mqtts://[::1]/plant/{machine_id}/readings?qos=1&retain=true")
    assert t.kind == "mqtt" and t.hosts == [("::1", 8883)]
    assert t.topic == "plant/{machine_id}/readings"
    sink = MqttSink(t)
    assert sink.qos == 1 and sink.retain
    assert parse_target("mqtt://broker/t").hosts == [("broker", 1883)]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://localhost/t", "start with kafka://"),
        ("kafka:///topic", "needs a broker host"),
        ("kafka://localhost:9092", "Add the topic"),
        ("kafka://localhost:99999/t", "Invalid port"),
        ("kafka://localhost/bad topic", "Kafka topic names"),
        ("kafka://localhost/t?bootstrap.servers=x", "cannot be set"),
        ("mqtt://localhost/plant/+/x", "wildcards"),
        ("mqtt://localhost/t?qos=3", "qos must be"),
        ("mqtt://localhost/t?acks=all", "Unknown MQTT option"),
        ("mqtt://a,b/t", "one broker host"),
        ("mqtt://localhost/t/{}", "Empty {}"),
    ],
)
def test_bad_targets(url, message):
    with pytest.raises(SinkError, match=message):
        parse_target(url)


def test_messages_are_json_and_topics_take_row_values():
    row = {
        "machine_id": 7,
        "at": dt.datetime(2026, 12, 16, 18, 0, tzinfo=dt.UTC),
        "temp": Decimal("71.25"),
        "count": Decimal("3"),
        "id": uuid.UUID(int=1),
        "note": None,
        "ok": True,
    }
    assert json.loads(encode(row)) == {
        "machine_id": 7,
        "at": "2026-12-16T18:00:00+00:00",
        "temp": 71.25,
        "count": 3,
        "id": "00000000-0000-0000-0000-000000000001",
        "note": None,
        "ok": True,
    }
    assert render_topic("plant/{machine_id}/{ note }", row) == "plant/7/"


def test_missing_extra_says_what_to_install(monkeypatch):
    monkeypatch.setattr(sinks, "available", lambda kind: False)
    with pytest.raises(SinkError, match=r"flask-db-datafaker\[mqtt\]"):
        sinks.make_sink("mqtt://localhost/t")


def test_unreachable_mqtt_broker_is_a_clear_error():
    pytest.importorskip("paho.mqtt")
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    sink = sinks.make_sink(f"mqtt://127.0.0.1:{port}/t")
    with pytest.raises(SinkError, match="Could not reach MQTT broker"):
        sink.open(["a"])


# -- streams -----------------------------------------------------------------------------


def test_stream_publishes_without_writing_the_table(filled):
    engine = make_engine(build_sqlite_url(filled, read_only=True), read_only=True)
    info = describe_table(engine, "readings")
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=1, locale="en_US")
    sink = FakeSink("mqtt://localhost/plant/{machine_id}")
    job = StreamJob("j", "c", "readings", rows_per_tick=4, interval=0.1, started_at=None)
    run_stream(engine, info, gen, job, max_ticks=3, sink=sink)
    assert job.status == "stopped" and job.inserted == 12
    assert sink.opened and sink.closed
    assert len(sink.rows) == 12 and {r["machine_id"] for r in sink.rows} <= {1, 2, 3}
    assert readings(filled) == 0


def test_stream_fails_when_the_topic_names_a_column_not_generated(filled):
    engine = make_engine(build_sqlite_url(filled))
    info = describe_table(engine, "readings")
    gen = build_generator(engine, info, [suggest(c) for c in info.columns], seed=1, locale="en_US")
    sink = FakeSink("kafka://localhost/t?key=nope")
    job = StreamManager().start(
        connection_id="c",
        engine=engine,
        info=info,
        generator=gen,
        rows_per_tick=1,
        interval=0.1,
        sink=sink,
    )
    job._thread.join(5)
    assert job.status == "failed" and "nope" in job.error
    assert job.target == "kafka://localhost:9092/t?key=nope"
    assert sink.closed


# -- CLI, plan files and web UI ----------------------------------------------------------


def test_cli_stream_to(filled, fake_sink, capsys):
    url = f"sqlite:///{filled}"
    target = "mqtt://localhost/plant/{machine_id}"
    args = ["stream", "readings", "--url", url, "-n", "2", "-i", "0.1", "--ticks", "2"]
    assert main_ok([*args, "--to", target]) == 0
    out = capsys.readouterr().out
    assert "to mqtt://localhost:1883/plant/{machine_id}" in out
    assert "Published 4 rows in 2 ticks." in out
    assert len(fake_sink[0].rows) == 4 and readings(filled) == 0


def test_plan_file_stream_to(filled, fake_sink, tmp_path, capsys):
    plan = tmp_path / "plan.toml"
    plan.write_text('[tables.readings]\nstream_to = "kafka://localhost:9092/telemetry"\n')
    args = ["stream", "readings", "--url", f"sqlite:///{filled}", "-i", "0.1", "--ticks", "1"]
    assert main_ok([*args, "--plan", str(plan)]) == 0
    assert fake_sink[0].target.topic == "telemetry"
    # --to wins over the plan file.
    assert main_ok([*args, "--plan", str(plan), "--to", "mqtt://localhost/x"]) == 0
    assert fake_sink[1].target.kind == "mqtt"
    assert "Published 1 rows" in capsys.readouterr().out


def test_plan_file_checks_stream_to():
    with pytest.raises(PlanFileError, match="stream_to: Stream targets start"):
        loads_plan(b'[tables.t]\nstream_to = "redis://x/y"\n')
    with pytest.raises(PlanFileError, match="stream_to must be text"):
        loads_plan(b"[tables.t]\nstream_to = 1\n")


def test_written_plan_mentions_stream_to(filled):
    engine = make_engine(build_sqlite_url(filled))
    text = dump_plan([describe_table(engine, "readings")])
    assert '# stream_to = "kafka://localhost:9092/telemetry"' in text
    loads_plan(text.encode())  # still a valid plan


def test_web_streams_to_a_broker_on_a_read_only_connection(client, filled, fake_sink):
    client.post("/connect/sqlite", data={"path": str(filled), "read_only": "y"})
    res = client.post(
        "/tables/readings",
        data={
            "rows": "5",
            "locale": "en_US",
            "tick_rows": "2",
            "interval": "0.1",
            "stream_to": "mqtt://user:secret@localhost/plant/{machine_id}",
            "stream": "1",
        },
        follow_redirects=True,
    )
    assert b"to mqtt://user@localhost:1883/plant/{machine_id}" in res.data
    assert b"secret" not in res.data
    jobs = client.get("/streams.json").get_json()
    assert jobs[0]["target"] == "mqtt://user@localhost:1883/plant/{machine_id}"
    end = time.time() + 5
    while not fake_sink[0].rows and time.time() < end:
        time.sleep(0.02)
    client.post("/disconnect")
    assert fake_sink[0].rows and fake_sink[0].closed and readings(filled) == 0


def test_web_bad_target_is_shown(client, filled):
    client.post("/connect/sqlite", data={"path": str(filled)})
    res = client.post(
        "/tables/readings",
        data={"rows": "5", "locale": "en_US", "stream_to": "ftp://x/y", "stream": "1"},
    )
    assert b"Stream targets start with kafka://" in res.data


def test_web_plan_round_trip_keeps_stream_to(client, filled):
    client.post("/connect/sqlite", data={"path": str(filled)})
    target = "kafka://localhost:9092/telemetry"
    res = client.post(
        "/tables/readings",
        data={"rows": "5", "locale": "en_US", "stream_to": target, "download_plan": "1"},
    )
    assert f'stream_to = "{target}"'.encode() in res.data


def main_ok(argv):
    from datafaker.__main__ import main

    return main(argv)
