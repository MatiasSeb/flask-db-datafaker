# Contributing to datafaker

Thanks for helping! Bug reports, new generators, database fixes and docs are all welcome.

## Before you start

- **Questions or ideas:** open a [Discussion](https://github.com/MatiasSeb/flask-db-datafaker/discussions).
- **Bugs and feature requests:** use the [issue forms](https://github.com/MatiasSeb/flask-db-datafaker/issues/new/choose).
- **Security issues:** report them privately, see [SECURITY.md](SECURITY.md).
- For larger changes, open an issue first so we can agree on the approach.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```bash
git clone https://github.com/MatiasSeb/flask-db-datafaker
cd flask-db-datafaker
uv sync --all-extras        # or only the drivers you need, e.g. --extra postgres
uv run datafaker --debug    # web UI on http://127.0.0.1:5000
```

## Checks

Run these before opening a pull request. CI runs the same ones on Python 3.12, 3.13 and 3.14.

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The PostgreSQL tests are skipped unless you point them at a throwaway database:

```bash
DATAFAKER_TEST_PG_URL=postgresql://user:password@localhost:5432/postgres uv run pytest tests/test_postgres.py
```

Streams to Kafka and MQTT are tested against real brokers the same way:

```bash
docker run -d -p 9092:9092 apache/kafka:4.1.1
docker run -d -p 1883:1883 eclipse-mosquitto:2 mosquitto -c /mosquitto-no-auth.conf
DATAFAKER_TEST_KAFKA=localhost:9092 DATAFAKER_TEST_MQTT=localhost:1883 uv run --extra kafka --extra mqtt pytest tests/test_brokers.py
```

## Code layout

| Path | What lives there |
| --- | --- |
| `src/datafaker/db/` | Engines, connection URLs, read-only sessions, schema introspection and cloning |
| `src/datafaker/generate/` | Generation strategies, heuristics, inserts, streaming, export and sandbox |
| `src/datafaker/web/` | Flask routes, forms and templates |
| `src/datafaker/__main__.py` | The `datafaker` CLI |

A new generation strategy goes in `generate/strategies.py`; if it should be picked automatically, add a rule to `generate/heuristics.py`. Add tests next to the existing ones in `tests/`.

## Pull requests

- Keep each PR focused on one change and add tests for it.
- Add a line to `CHANGELOG.md` under "Unreleased".
- The UI, docs and code are in English.

By contributing you agree that your work is released under the [MIT License](LICENSE) and that you follow the [Code of Conduct](CODE_OF_CONDUCT.md).
