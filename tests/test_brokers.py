"""Streams to real brokers. Run with a Kafka and an MQTT broker, e.g.::

    docker run -d -p 9092:9092 apache/kafka:4.1.1
    docker run -d -p 1883:1883 eclipse-mosquitto:2 mosquitto -c /mosquitto-no-auth.conf
    DATAFAKER_TEST_KAFKA=localhost:9092 DATAFAKER_TEST_MQTT=localhost:1883 \\
        uv run --extra kafka --extra mqtt pytest tests/test_brokers.py
"""

import json
import os
import secrets
import socket
import threading
import time

import pytest

from datafaker.__main__ import main
from datafaker.generate.sinks import SinkError, make_sink

KAFKA = os.environ.get("DATAFAKER_TEST_KAFKA")
MQTT = os.environ.get("DATAFAKER_TEST_MQTT")


@pytest.fixture
def plant(sqlite_db):
    url = f"sqlite:///{sqlite_db}"
    assert main(["fill", "machines", "-n", "3", "--url", url, "--seed", "1"]) == 0
    return url


def stream(url, target, ticks=3, rows=4):
    args = ["stream", "readings", "--url", url, "-n", str(rows), "-i", "0.1"]
    return main([*args, "--ticks", str(ticks), "--seed", "7", "--to", target])


@pytest.mark.skipif(not KAFKA, reason="DATAFAKER_TEST_KAFKA not set")
def test_kafka_stream(plant, capsys):
    from confluent_kafka import Consumer

    topic = f"datafaker-{secrets.token_hex(4)}"
    assert stream(plant, f"kafka://{KAFKA}/{topic}?key=machine_id") == 0
    assert "Published 12 rows in 3 ticks." in capsys.readouterr().out

    consumer = Consumer(
        {
            "bootstrap.servers": KAFKA,
            "group.id": topic,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([topic])
    messages = []
    end = time.time() + 30
    while len(messages) < 12 and time.time() < end:
        msg = consumer.poll(1)
        if msg is not None and msg.error() is None:
            messages.append(msg)
    consumer.close()
    assert len(messages) == 12
    for msg in messages:
        row = json.loads(msg.value())
        assert set(row) >= {"machine_id", "temperature", "rpm"}
        assert msg.key() == str(row["machine_id"]).encode()


@pytest.mark.skipif(not KAFKA, reason="DATAFAKER_TEST_KAFKA not set")
def test_kafka_unreachable_is_a_clear_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    sink = make_sink(f"kafka://127.0.0.1:{port}/t?socket.connection.setup.timeout.ms=1000")
    with pytest.raises(SinkError, match="Could not reach Kafka"):
        sink.open(["a"])


@pytest.mark.skipif(not MQTT, reason="DATAFAKER_TEST_MQTT not set")
def test_mqtt_stream_with_a_topic_per_machine(plant, capsys):
    import paho.mqtt.client as mqtt

    prefix = f"datafaker/{secrets.token_hex(4)}"
    host, _, port = MQTT.partition(":")
    received = []
    subscribed = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = lambda c, *_: c.subscribe(f"{prefix}/#", qos=1)
    client.on_subscribe = lambda *_: subscribed.set()
    client.on_message = lambda _c, _u, msg: received.append(msg)
    client.connect(host, int(port or 1883))
    client.loop_start()
    try:
        assert subscribed.wait(10)
        assert stream(plant, f"mqtt://{MQTT}/{prefix}/{{machine_id}}/readings?qos=1") == 0
        end = time.time() + 10
        while len(received) < 12 and time.time() < end:
            time.sleep(0.05)
    finally:
        client.disconnect()
        client.loop_stop()
    assert "Published 12 rows in 3 ticks." in capsys.readouterr().out
    assert len(received) == 12
    for msg in received:
        row = json.loads(msg.payload)
        assert msg.topic == f"{prefix}/{row['machine_id']}/readings"
