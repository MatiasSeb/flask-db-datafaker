"""Stream targets other than the database: publish each generated row to Kafka or MQTT.

A target is a URL, the same in the CLI (``stream --to``), plan files (``stream_to``) and
the web UI::

    kafka://localhost:9092/telemetry
    kafka://user:pass@broker1:9092,broker2:9092/telemetry?key=machine_id&security.protocol=SASL_SSL
    mqtt://localhost:1883/plant/{machine_id}/readings?qos=1
    mqtts://user:pass@broker.example.com/sensors/{sensor_id}

Each row becomes one JSON object. ``{column}`` in a topic is replaced by that row's value,
so every machine or sensor gets its own topic. Kafka's ``key`` names the column used as
the message key (same key, same partition, kept in order); other Kafka query parameters
are passed to librdkafka as they are, e.g. ``security.protocol`` or ``sasl.mechanism``.
MQTT takes ``qos`` (0, 1 or 2), ``retain`` and ``client_id``.

The client libraries are optional extras: ``flask-db-datafaker[kafka]`` (confluent-kafka)
and ``flask-db-datafaker[mqtt]`` (paho-mqtt).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import secrets
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import parse_qsl, unquote, urlsplit

SCHEMES = {"kafka": "kafka", "mqtt": "mqtt", "mqtts": "mqtt"}
EXTRAS = {"kafka": ("confluent_kafka", "kafka"), "mqtt": ("paho.mqtt", "mqtt")}
CONNECT_TIMEOUT = 10.0
FLUSH_TIMEOUT = 10.0
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
KAFKA_TOPIC = re.compile(r"^[A-Za-z0-9._\-{}]+$")
# Kafka options a URL may not set: they would break how datafaker sends messages.
KAFKA_RESERVED = {"bootstrap.servers", "on_delivery", "error_cb"}


class SinkError(ValueError):
    """The target URL is wrong, the broker cannot be reached or rejected a message."""


def available(kind: str) -> bool:
    module, _ = EXTRAS[kind]
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def _require(kind: str) -> None:
    if not available(kind):
        _, extra = EXTRAS[kind]
        name = "Kafka" if kind == "kafka" else "MQTT"
        raise SinkError(
            f'{name} support is not installed: pip install "flask-db-datafaker[{extra}]".'
        )


# -- target URLs -------------------------------------------------------------------------


@dataclass
class Target:
    kind: str  # kafka or mqtt
    scheme: str
    hosts: list[tuple[str, int]]
    topic: str
    username: str | None = None
    password: str | None = None
    options: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """The URL without its password, safe to show and log."""
        auth = f"{self.username}@" if self.username else ""
        hosts = ",".join(f"{_host(h)}:{p}" for h, p in self.hosts)
        query = "&".join(f"{k}={v}" for k, v in self.options.items())
        return f"{self.scheme}://{auth}{hosts}/{self.topic}" + (f"?{query}" if query else "")

    @property
    def columns(self) -> set[str]:
        """Columns the topic or the message key take values from."""
        names = set(PLACEHOLDER.findall(self.topic))
        if self.kind == "kafka" and self.options.get("key"):
            names.add(self.options["key"])
        return names


def _host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def parse_target(url: str) -> Target:
    url = url.strip()
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme not in SCHEMES:
        raise SinkError(
            "Stream targets start with kafka://, mqtt:// or mqtts://, "
            "e.g. kafka://localhost:9092/telemetry."
        )
    kind = SCHEMES[scheme]
    parts = urlsplit(url)
    netloc = parts.netloc
    username = password = None
    if "@" in netloc:
        auth, netloc = netloc.rsplit("@", 1)
        user, _, pwd = auth.partition(":")
        username, password = unquote(user) or None, unquote(pwd) or None
    default_port = {"kafka": 9092, "mqtt": 1883, "mqtts": 8883}[scheme]
    hosts = [_parse_host(h, default_port) for h in netloc.split(",") if h.strip()]
    if not hosts:
        raise SinkError(f"{scheme}:// needs a broker host, e.g. {scheme}://localhost/topic.")
    if kind == "mqtt" and len(hosts) > 1:
        raise SinkError("MQTT takes one broker host.")
    topic = unquote(parts.path.lstrip("/"))
    if not topic:
        raise SinkError(f"Add the topic after the host, e.g. {scheme}://localhost/telemetry.")
    options = dict(parse_qsl(parts.query, keep_blank_values=True))
    target = Target(kind, scheme, hosts, topic, username, password, options)
    _validate(target)
    return target


def _parse_host(raw: str, default_port: int) -> tuple[str, int]:
    raw = raw.strip()
    if raw.startswith("["):  # [::1]:9092
        host, _, rest = raw[1:].partition("]")
        port = rest.removeprefix(":")
    else:
        host, _, port = raw.rpartition(":") if raw.count(":") == 1 else (raw, "", "")
    if not port:
        return host, default_port
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise SinkError(f"Invalid port in {raw!r}.")
    return host, int(port)


def _validate(target: Target) -> None:
    for name in PLACEHOLDER.findall(target.topic):
        if not name.strip():
            raise SinkError("Empty {} in the topic: write a column name inside, e.g. {machine_id}.")
    if target.kind == "kafka":
        if not KAFKA_TOPIC.match(target.topic):
            raise SinkError(
                "Kafka topic names use only letters, digits, '.', '_' and '-' "
                "(plus {column} placeholders)."
            )
        reserved = sorted(set(target.options) & KAFKA_RESERVED)
        if reserved:
            raise SinkError(f"{', '.join(reserved)} cannot be set in the URL.")
        return
    if "+" in target.topic or "#" in target.topic:
        raise SinkError("MQTT wildcards (+ and #) are for subscribing, not for publishing.")
    unknown = sorted(set(target.options) - {"qos", "retain", "client_id"})
    if unknown:
        raise SinkError(f"Unknown MQTT option {', '.join(unknown)}: use qos, retain or client_id.")
    if target.options.get("qos", "0") not in {"0", "1", "2"}:
        raise SinkError("MQTT qos must be 0, 1 or 2.")
    if target.options.get("retain", "false").lower() not in {"true", "false", "1", "0"}:
        raise SinkError("MQTT retain must be true or false.")


# -- messages ----------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    """JSON friendly value: times in ISO 8601, decimals as numbers."""
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value


def encode(row: dict[str, Any]) -> bytes:
    return json.dumps(
        {k: _plain(v) for k, v in row.items()}, ensure_ascii=False, separators=(",", ":")
    ).encode()


def _text(value: Any) -> str:
    plain = _plain(value)
    return "" if plain is None else str(plain)


def render_topic(template: str, row: dict[str, Any]) -> str:
    return PLACEHOLDER.sub(lambda m: _text(row.get(m.group(1).strip())), template)


# -- sinks -------------------------------------------------------------------------------


class Sink(Protocol):
    target: Target

    def open(self, columns: Sequence[str]) -> None: ...

    def send(self, rows: Sequence[dict[str, Any]]) -> int: ...

    def close(self) -> None: ...


def make_sink(url: str | Target) -> Sink:
    target = parse_target(url) if isinstance(url, str) else url
    _require(target.kind)
    return KafkaSink(target) if target.kind == "kafka" else MqttSink(target)


def check_columns(target: Target, columns: Sequence[str]) -> None:
    missing = sorted(target.columns - set(columns))
    if missing:
        raise SinkError(
            f"The target uses {', '.join(missing)}, which is not generated. "
            f"Generated columns: {', '.join(columns)}."
        )


class KafkaSink:
    def __init__(self, target: Target) -> None:
        self.target = target
        self._producer: Any = None
        self._error: str | None = None
        self._key = target.options.get("key") or None

    def config(self) -> dict[str, Any]:
        t = self.target
        config: dict[str, Any] = {
            "bootstrap.servers": ",".join(f"{_host(h)}:{p}" for h, p in t.hosts),
            "client.id": "datafaker",
            # A dev tool should say quickly that the broker is gone, not after 5 minutes.
            "message.timeout.ms": 10_000,
            "linger.ms": 5,
        }
        if t.username:
            config["sasl.username"] = t.username
            config["sasl.password"] = t.password or ""
            config["sasl.mechanism"] = "PLAIN"
            config["security.protocol"] = "SASL_PLAINTEXT"
        config.update({k: v for k, v in t.options.items() if k != "key"})
        return config

    def open(self, columns: Sequence[str]) -> None:
        check_columns(self.target, columns)
        from confluent_kafka import KafkaException, Producer

        try:
            self._producer = Producer(self.config())
            # Fails fast when no broker answers, instead of on the first timed out message.
            self._producer.list_topics(timeout=CONNECT_TIMEOUT)
        except KafkaException as exc:
            hosts = ",".join(f"{h}:{p}" for h, p in self.target.hosts)
            raise SinkError(f"Could not reach Kafka at {hosts}: {exc.args[0]}") from None

    def _delivered(self, err: Any, _msg: Any) -> None:
        if err is not None and self._error is None:
            self._error = f"Kafka rejected a message: {err}"

    def send(self, rows: Sequence[dict[str, Any]]) -> int:
        if self._error:
            raise SinkError(self._error)
        for row in rows:
            topic = render_topic(self.target.topic, row)
            key = _text(row.get(self._key)).encode() if self._key else None
            while True:
                try:
                    self._producer.produce(topic, encode(row), key=key, on_delivery=self._delivered)
                    break
                except BufferError:  # local queue full: let the client send some first
                    self._producer.poll(0.5)
            self._producer.poll(0)
        # One flush per tick: a tick counts only rows the broker accepted.
        if self._producer.flush(FLUSH_TIMEOUT) > 0:
            raise SinkError("Kafka did not confirm every message in time.")
        if self._error:
            raise SinkError(self._error)
        return len(rows)

    def close(self) -> None:
        if self._producer is not None:
            self._producer.flush(FLUSH_TIMEOUT)
            self._producer = None


class MqttSink:
    def __init__(self, target: Target) -> None:
        self.target = target
        self._client: Any = None
        self._connected = threading.Event()
        self._error: str | None = None
        self.qos = int(target.options.get("qos", "0"))
        self.retain = target.options.get("retain", "false").lower() in {"true", "1"}

    def open(self, columns: Sequence[str]) -> None:
        check_columns(self.target, columns)
        import paho.mqtt.client as mqtt

        t = self.target
        client_id = t.options.get("client_id") or f"datafaker-{secrets.token_hex(4)}"
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        if t.username:
            client.username_pw_set(t.username, t.password)
        if t.scheme == "mqtts":
            client.tls_set()
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        host, port = t.hosts[0]
        try:
            client.connect(host, port, keepalive=30)
        except OSError as exc:
            raise SinkError(f"Could not reach MQTT broker at {host}:{port}: {exc}") from None
        client.loop_start()
        self._client = client
        if not self._connected.wait(CONNECT_TIMEOUT) or self._error:
            error = self._error or f"No answer from the MQTT broker at {host}:{port}."
            self.close()
            raise SinkError(error)

    def _on_connect(self, _client, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            self._error = f"The MQTT broker refused the connection: {reason_code}"
        self._connected.set()

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure and self._error is None:
            self._error = f"Lost the MQTT connection: {reason_code}"

    def send(self, rows: Sequence[dict[str, Any]]) -> int:
        if self._error:
            raise SinkError(self._error)
        pending = []
        for row in rows:
            info = self._client.publish(
                render_topic(self.target.topic, row), encode(row), qos=self.qos, retain=self.retain
            )
            if info.rc != 0:
                raise SinkError(f"Could not publish to MQTT (error {info.rc}).")
            pending.append(info)
        # QoS 0 waits until the message is written to the socket, 1 and 2 for the broker.
        for info in pending:
            info.wait_for_publish(FLUSH_TIMEOUT)
            if not info.is_published():
                raise SinkError(self._error or "The MQTT broker did not confirm a message.")
        return len(rows)

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.disconnect()
            client.loop_stop()
