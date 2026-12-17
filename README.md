# flask-db-datafaker

A local web tool that connects to your **development** database, reads its tables and fills them with realistic fake data. Built for dashboards and prototypes that need data before the real source (APIs, PLCs, sensors) exists.

[![CI](https://github.com/MatiasSeb/flask-db-datafaker/actions/workflows/ci.yml/badge.svg)](https://github.com/MatiasSeb/flask-db-datafaker/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/flask-db-datafaker)](https://pypi.org/project/flask-db-datafaker/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

## How it works

![A table page: each column with its suggested fill strategy](https://raw.githubusercontent.com/MatiasSeb/flask-db-datafaker/master/docs/screenshots/table.png)

1. Pick your engine and connect.
2. Open a table. datafaker suggests how to fill each column from its type and name: `email` gets emails, `created_at` recent dates, `temperature` or `rpm` a realistic sensor signal, `energy_kwh` a meter that only goes up, `solar_irradiance` a daily curve, `machine_status` states that last a while (see [Data profiles](#data-profiles)), foreign keys reuse ids that already exist, auto-increment keys are left to the database.
3. Adjust any column (ranges, lists, patterns, % of NULLs, Faker provider), choose the number of rows, a seed and the language of the data.
4. Preview ten rows, then insert. Rows go in batches inside a single transaction: either all of them are written or none.

Fill parent tables before child tables, so foreign keys have something to point to.

![Preview of ten generated sensor readings before inserting](https://raw.githubusercontent.com/MatiasSeb/flask-db-datafaker/master/docs/screenshots/preview.png)

### Not writing to your database

If you don't want datafaker to touch your data, tick **Read-only** when connecting. The app then only offers to export: on PostgreSQL and MySQL the session itself is read-only, on Oracle every transaction is opened read-only and SQLite is opened read-only; SQL Server has no such switch, so there datafaker refuses writes on its side and a database user with read-only grants is safer.

![The Export page: pick tables, rows and format](https://raw.githubusercontent.com/MatiasSeb/flask-db-datafaker/master/docs/screenshots/export.png)

Exports are available on every connection: **Download** on a table page (with your column settings) or the **Export** page for several tables at once. Formats:

| Format | Contents |
|---|---|
| CSV | one file, or a zip with one CSV per table |
| JSON | `{"table": [rows...]}` |
| SQL | `INSERT` script for your engine, in foreign key order, that also moves auto-increment counters |
| SQLite | a ready to use `.sqlite` file with the tables, keys and rows |
| Parquet | one typed `.parquet` file, or a zip with one per table; needs the extra: `pip install "flask-db-datafaker[parquet]"` |

Foreign keys whose parent table is in the same export point to rows of the export, so the dataset is self-contained; the others point to rows that already exist in your database.

### Sandbox: a throwaway copy of your schema

**Sandbox** copies the structure of your tables (columns, primary, unique and foreign keys, auto-increment keys) into a new SQLite file and fills it, then switches the UI to it. Your database is only read. Point your dashboard at the sandbox and delete the file when you are done.

For a PostgreSQL or MySQL sandbox, start a disposable container and give its URL to the CLI; the target must be empty:

```sh
docker run --rm -d --name df-sandbox -p 55432:5432 -e POSTGRES_PASSWORD=sandbox postgres:17
datafaker sandbox --to "postgresql://postgres:sandbox@localhost:55432/postgres" -n 1000
# ...use it, then:
docker stop df-sandbox
```

Types are copied in their portable form: engine-specific ones such as `inet` become text. Indexes on plain columns and composite unique keys are copied too. CHECK constraints are SQL written for one engine, so they are copied only when the sandbox uses the same engine as your database (PostgreSQL to PostgreSQL, for example). Server defaults and expression indexes are not copied; the sandbox summary lists what was left out.

### Streaming

From a table page, **Start streaming** keeps inserting N rows every X seconds in the background, which is handy to watch a dashboard update live. Sensor columns keep drifting smoothly between ticks and time series columns use the current time. A stream picks up where the table left off: each sensor signal, meter and machine state (per group with `group_by`) continues from its last value in the table, and time series continue after the latest time already written, spreading each tick's rows up to now, so times only move forward and ticks never overlap. The **Streams** page shows each stream's progress and lets you stop it; disconnecting stops them all.

![The Streams page with one running stream](https://raw.githubusercontent.com/MatiasSeb/flask-db-datafaker/master/docs/screenshots/streams.png)

#### To Kafka or MQTT

A stream can also publish its rows to a message broker instead of inserting them, to simulate live telemetry for a consumer, a pipeline or an IoT dashboard. Put the target in **Send to** on the table page, or pass `--to` to `datafaker stream`:

```sh
pip install "flask-db-datafaker[kafka]"   # or [mqtt]

datafaker stream readings -n 10 -i 1 --to "kafka://localhost:9092/telemetry?key=machine_id"
datafaker stream readings -i 0.5 --to "mqtt://localhost:1883/plant/{machine_id}/readings?qos=1"
```

Each row becomes one JSON message (`{"machine_id": 3, "temperature": 71.4, "read_at": "2026-12-16T18:00:00+00:00"}`), with the same strategies, seed, plan file and continuation as a stream into the table. The table is only read, to find foreign keys and where each signal left off, so this works on read-only connections too.

| Target | Settings |
| --- | --- |
| `kafka://host:9092[,host2:9092]/topic` | `key=column` sets the message key (same key, same partition, kept in order). Any other parameter goes to the client as is, e.g. `acks=all`, `security.protocol=SASL_SSL`, `sasl.mechanism=SCRAM-SHA-256`. `user:pass@` before the host turns on SASL. |
| `mqtt://host:1883/topic` or `mqtts://host:8883/topic` (TLS) | `qos=0`, `1` or `2`; `retain=true`; `client_id=...`; `user:pass@` before the host. |

`{column}` in a topic is replaced by that row's value, so each machine or sensor gets its own topic: `mqtt://localhost/plant/{machine_id}/readings`. In a plan file, `stream_to = "kafka://localhost:9092/telemetry"` under `[tables.readings]` does the same as `--to`, which wins when both are given. The **Streams** page and the command line show targets without their password.

To try it locally:

```sh
docker run -d -p 9092:9092 apache/kafka:4.1.1
docker run -d -p 1883:1883 eclipse-mosquitto:2 mosquitto -c /mosquitto-no-auth.conf
```

## Command line

Every command except `serve` takes the database from `--url` or, better, from the `DATAFAKER_URL` environment variable, so the password stays out of your shell history.

```sh
export DATAFAKER_URL="postgresql://dev:secret@localhost:5432/app"

datafaker tables                         # list tables
datafaker tables readings                # show how each column would be filled
datafaker fill machines -n 50            # insert 50 rows and exit
datafaker fill readings -n 100000 --seed 42 --locale es_CL
datafaker stream readings -n 5 -i 1      # 5 rows every second until Ctrl+C
datafaker stream readings --to mqtt://localhost/plant/{machine_id}   # publish instead
datafaker export --all -n 1000 -f sqlite -o dataset.sqlite   # opens the database read-only
datafaker sandbox --to sandbox.sqlite -n 500                  # copy schema, fill the copy
datafaker plan -o plan.toml              # write the plan, edit it, then use --plan
datafaker serve --port 8000              # web UI (same as plain `datafaker`)
```

### Plan files: choose how each column is filled

By default the CLI uses the suggested plan for every column. To change it, write the plan to a file, edit it, and pass it back with `--plan`:

```sh
datafaker plan -o plan.toml              # suggested plan of every table (or name some)
datafaker tables readings --plan plan.toml   # check what will be generated
datafaker fill readings --plan plan.toml
datafaker export --plan plan.toml -f sqlite -o dataset.sqlite   # the plan's tables
```

A plan file only needs what you want to change; every other column keeps the suggestion:

```toml
locale = "es_CL"
seed = 42                      # same file, same data
timezone = "UTC"               # zone of generated times (default UTC)

[tables.readings]
rows = 5000                    # used by fill, export and sandbox unless you pass -n
stream_to = "kafka://localhost:9092/telemetry"   # optional: where `stream` publishes

[tables.readings.columns.temperature]
strategy = "walk"              # sensor signal
min = 40
max = 85
null_pct = 2                   # 2% of rows get NULL

[tables.readings.columns.rpm]
strategy = "walk"
min = 0
max = 1800
group_by = "machine_id"        # one signal per machine instead of one shared curve

[tables.readings.columns.status]
strategy = "state"             # stays a while, then changes
values = "running:70,idle:20,fault:5,maintenance:5"   # value:weight
group_by = "machine_id"
```

In the web UI, **Plan file** on a table page downloads the settings you chose there (columns, rows, seed, language) as such a file, and loads one back.

`group_by` on a `walk`, `counter` or `state` column keeps a separate signal for each value of another column of the same table, each starting from its own point (drawn from the seed, so still reproducible). Without it, every machine shares one curve. The web UI has the same setting, **Separate signal per (column)**.

### Rows per parent: realistic relations between tables

A foreign key column picks a key of the referenced table for each row. By default every parent is equally likely, so 5000 readings over 50 machines give each machine about 100. Real data is rarely that even, so a `foreign_key` column takes these settings:

```toml
[tables.readings.columns.machine_id]
distribution = "zipf"     # uniform (default), zipf or pareto
skew = 1.2                # higher = rows more concentrated on the busiest parents
parents_pct = 90          # 10% of the machines never report
min_per_parent = 5        # every machine that reports has at least 5 readings
max_per_parent = 2000     # and at most 2000 (0 = no limit)
```

`zipf` gives the n-th busiest parent a weight of `1 / n^skew`, so a few machines produce most readings and a long tail produces few. `pareto` draws heavy-tailed weights, about 80/20 with `skew = 1`. Which parents are the busy ones is drawn from the seed, not from the key order. Rows already in the table count toward `min_per_parent` and `max_per_parent` when you `fill` or `stream`, so `max_per_parent = 1` keeps a one-to-one relation across runs, and a fill that needs more rows than the parents can take stops before writing and says so. The same settings appear in the web UI next to any foreign key column (**Rows per parent**), and exports spread the children over the parent rows generated in the same file.

Times (time series, recent dates) are written in UTC unless you choose otherwise: `timezone` in the plan file, `--timezone` on the command line (`UTC`, `local` or a name such as `America/Santiago`), or `DATAFAKER_TIMEZONE` for the web UI and as the default of every command. Columns without a time zone get the wall clock time of that zone.

Options given on the command line (`-n`, `--seed`, `--locale`, `--timezone`) win over the file. A mistake in the file stops the command before anything is written and names the table and column, e.g. `plan.toml: readings.rpm: uuid does not fit the column type INTEGER`. Strategies and their settings are the same as in the web UI; `datafaker plan` lists them at the top of the file.

### Data quality issues on purpose

Clean data does not test much. To check how a pipeline, a validation or a dashboard copes with dirty data, ask for a share of problems on top of the plan:

```sh
datafaker export readings -n 5000 --inject-nulls 2 --inject-duplicates 1 \
    --inject-out-of-range 1 --inject-invalid 0.5 -o readings.csv
```

| Option | Plan file key | What it does |
| --- | --- | --- |
| `--inject-duplicates` | `duplicate_pct` | rows that repeat an earlier row |
| `--inject-nulls` | `null_pct` | empty values, also in NOT NULL columns (files only) |
| `--inject-out-of-range` | `out_of_range_pct` | numbers beyond min and max (or far from the mean), meters that read negative, dates in the future or `1970-01-01`, values not in the list, references to missing parents (files only) |
| `--inject-invalid` | `invalid_pct` | wrong formats: `" text "`, `N/A`, wrong case, emails without `@`, `12,5`, `31/12/2026`, `yes` for a boolean |

Percentages are of values (of rows for duplicates). The options apply to every column but the primary key and work with `fill`, `stream`, `export` and `sandbox`. A plan file can set them per table, and per column:

```toml
[tables.readings.quality]
duplicate_pct = 1
null_pct = 2

[tables.readings.quality.columns.temperature]
out_of_range_pct = 5           # this column only
```

Where the rows go decides what is possible. A database refuses values that break its constraints, so inserts, streams, the sandbox and SQL or SQLite exports leave those problems out and list them: NULL in NOT NULL columns, text in number or date columns, values in key, unique, foreign key or CHECK columns. A duplicate row there gets its own keys. CSV, JSON and Parquet files take every problem, including exact duplicate rows. Problems have their own random generator: with a seed, the clean data is the same as without them, with the same problems on top. In the web UI, **Data quality issues** on a table page and on the export page set the table wide percentages.

## Data profiles

Besides Faker values, ranges, lists and patterns, each column can use one of these strategies. They are picked automatically from the column name when it says what it holds (English or Spanish), and you can choose them for any numeric or text column in the web UI or a plan file:

| Strategy | What it produces | Settings |
|---|---|---|
| `walk` | Sensor signal that drifts smoothly between min and max | `min`, `max`, `step`, `decimals`, `group_by`, `spike_pct` |
| `counter` | Meter that only goes up: energy, odometer, hour meter, pieces produced | `start`, `min_increase`, `max_increase`, `decimals`, `group_by` |
| `cycle` | Value that follows the time of the row: a smooth daily wave or a daylight curve (zero at night) | `min`, `max`, `shape` (`sine` or `daylight`), `peak_hour`, `period_hours`, `noise`, `decimals` |
| `normal` | Measurement around a target, like part dimensions or body weight | `mean`, `stddev`, `decimals`, `spike_pct` |
| `state` | State that lasts a number of rows, then changes, like a machine that runs, idles and fails | `values` (`value:weight,...`), `avg_rows`, `group_by` |
| `choice` | One of a list, optionally weighted (`A:70,B:20,C:10`) | `values` |
| `correlated` | Follows another column of the same row: power rises with temperature, fuel use with speed, power draw with the machine state | `source`, `factor`, `offset`, `exponent`, `map`, `noise`, `min`, `max`, `decimals` |

`spike_pct` turns that % of rows into anomalies: a `walk` jumps above its max for one row and then goes on as before, a `normal` value falls more than three standard deviations from the target. A `cycle` reads the table's time series column (or the current time), so with hourly readings over a few days the curve repeats every day; `period_hours = 168` and `peak_hour` counted from Monday 00:00 give a weekly cycle instead.

### Correlated columns

A `correlated` column is computed from another column of the same row: `offset + factor * source ^ exponent`, plus up to `noise` either way, kept between `min` and `max` when you set them. The source can use any strategy (a sensor `walk`, a `cycle`, a `counter`, even another correlated column), so spikes and daily cycles carry over. Text sources such as a machine state or a shift get a number per value with `map`:

```toml
[tables.readings.columns.power_kw]
strategy = "correlated"
source = "temperature"         # power rises with temperature
factor = 0.8
offset = 10
noise = 1.5

[tables.readings.columns.fuel_lph]
strategy = "correlated"
source = "speed"
factor = 0.002
exponent = 2                   # fuel use grows with the square of speed
offset = 1.5
max = 40

[tables.readings.columns.power_draw]
strategy = "correlated"
source = "machine_status"
map = "running:45,idle:5,fault:0,maintenance:0"   # value:number
noise = 2
min = 0
```

Columns are generated in whatever order their sources need, so the source may come before or after in the table, and columns of a plan that follow nothing keep their values for the same seed. A NULL source gives NULL (or just `offset` when the column is NOT NULL). In the web UI, pick **Follows another column (correlated)** and choose the source in **Follows (column)**.

Columns recognized by name, by environment:

| Environment | Examples of column names |
|---|---|
| Industry and production | `temperature`, `rpm`, `pressure`, `vibration`, `torque`, `flow`, `level`, `oee`, `pieces_produced`, `run_hours`, `machine_status` (state), `fault_alarm` (rarely true), `shift`, `batch`, `quality_grade`, `board_thickness` |
| Energy | `energy_kwh` (counter), `voltage`, `current`, `power`, `power_factor`, `frequency`, `battery_soc`, `fuel_level`, `solar_irradiance` (daylight), `power_demand` (daily cycle) |
| Weather, environment and water | `ambient_temperature` and `outdoor_humidity` (daily cycles), `wind_speed`, `wind_direction`, `rainfall`, `co2`, `pm25`, `voc`, `ozone`, `noise_db`, `lux`, `ph`, `turbidity`, `conductivity`, `salinity`, `chlorine`, `dissolved_oxygen` |
| Agriculture | `soil_moisture`, `ndvi`, plus the weather columns |
| Health and wearables | `heart_rate`, `spo2`, `body_temp`, `glucose`, `systolic`, `diastolic`, `respiratory_rate`, `height`, `weight` |
| IT and telecom | `cpu_pct`, `memory_pct`, `disk_usage`, `latency_ms`, `rssi`, `bandwidth_mbps` |
| Fleet and mobility | `odometer` (counter), `speed`, `heading`, `altitude`, `fuel_level`, `passengers` and `occupancy` (daylight) |

Ranges are typical defaults: adjust them to your equipment, and integer and `NUMERIC(p, s)` columns get values that fit them.

## Supported databases

| Engine | Driver | Install extra |
|---|---|---|
| SQLite | built in | none |
| PostgreSQL | psycopg 3 | `postgres` |
| MySQL / MariaDB | PyMySQL | `mysql` |
| Oracle | python-oracledb (thin mode) | `oracle` |
| SQL Server | pyodbc + Microsoft ODBC Driver 18 | `mssql` |

## Quick start

With [uv](https://docs.astral.sh/uv/) or pipx:

```sh
uvx --from "flask-db-datafaker[all]" datafaker      # run without installing
pipx install "flask-db-datafaker[all]"              # or install the `datafaker` command
```

Pick only the drivers you need instead of `all`: `postgres`, `mysql`, `oracle`, `mssql`.

Then open http://127.0.0.1:5000, pick your engine and connect.

From a clone:

```sh
git clone https://github.com/MatiasSeb/flask-db-datafaker.git
cd flask-db-datafaker
uv sync --extra postgres      # or --extra mysql, --all-extras, ...
uv run datafaker
```

With Docker (publish the port on localhost only):

```sh
docker run --rm -p 127.0.0.1:5000:5000 ghcr.io/matiasseb/flask-db-datafaker
```

From inside the container, a database on your machine is reachable at `host.docker.internal`.

## Options

```
datafaker [serve] [--host 127.0.0.1] [--port 5000] [--debug]
```

| Environment variable | Default | Purpose |
|---|---|---|
| `DATAFAKER_SECRET_KEY` | random per run | Session signing key |
| `DATAFAKER_CONNECT_TIMEOUT` | `5` | Seconds to wait when connecting |
| `DATAFAKER_DEBUG` | off | Flask debug mode |
| `DATAFAKER_TIMEZONE` | `UTC` | Zone of generated times: `UTC`, `local` or e.g. `America/Santiago` |

## Security model

datafaker is meant to run on your own machine against databases you own. It binds to `127.0.0.1` by default and refuses `--debug` on any other interface. Credentials stay in server memory; the browser only holds an opaque connection id. **Do not expose it on a public network**: anyone who can reach it can make it connect to and write into any database it can reach.

## Development

```sh
uv sync --all-extras
uv run pytest            # PostgreSQL / MySQL tests run when DATAFAKER_TEST_PG_URL / DATAFAKER_TEST_MYSQL_URL is set
                         # Kafka / MQTT tests when DATAFAKER_TEST_KAFKA / DATAFAKER_TEST_MQTT is set (host:port)
uv run ruff check . && uv run ruff format --check .
```

Project layout:

```
src/datafaker/
  app.py          Flask app factory
  __main__.py     `datafaker` command
  config.py       settings from environment variables
  db/engines.py   supported engines and safe URL building
  db/introspect.py tables, columns, keys
  db/registry.py  open connections, kept server side
  db/schema.py    portable copy of table definitions
  generate/       strategies, heuristics, generator, inserts, streaming, export, sandbox,
                  plan files, Kafka and MQTT targets
  web/            forms and routes
  templates/, static/
tests/
```

## Roadmap

- [x] Modern packaging (uv, pyproject), tests, CI, Docker
- [x] Connect to the five engines and inspect tables, columns, PK, FK, unique
- [x] Fake data generation: SQL type and column-name heuristics with Faker, FK-aware, batch inserts, preview, reproducible seed
- [x] Industrial profiles (temperature, RPM, wind speed) and time series
- [x] Streaming mode: insert N rows every X seconds for real-time dashboards
- [x] CLI: `datafaker tables`, `fill`, `stream`
- [x] Export mode (CSV, JSON, SQL, SQLite, Parquet) and read-only connections
- [x] Disposable local sandbox: copy your schema into a throwaway database and fill that
- [x] Release on PyPI and ghcr.io
- [x] Per-column settings in the CLI: plan files
- [x] Download and load plan files in the web UI
- [x] Screenshots in the README
- [x] Oracle and SQL Server integration tests in CI
- [x] Per-group sensor signals, streams that continue the table, configurable time zone
- [x] Read-only connections enforced by Oracle too
- [x] Data profiles for many environments: meters, daily cycles, machine states, measurements around a target, anomalies, weighted lists
- [x] Correlated columns (e.g. power that follows the machine state)
- [x] Realistic relations between tables: skewed rows per parent (Zipf, Pareto), coverage, min and max per parent
- [x] Streams to Kafka and MQTT for live telemetry
- [x] Data quality issues on purpose: duplicates, nulls, out of range values, invalid formats

## Releasing

Bump `version` in `pyproject.toml`, add an entry to `CHANGELOG.md`, merge, then push a tag `vX.Y.Z`. The release workflow tests, publishes to PyPI (trusted publishing) and pushes the image to ghcr.io.

## License

[MIT](LICENSE) © Matias Bustos Lagos
