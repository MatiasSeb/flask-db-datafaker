# Changelog

## 1.4.0

**Upgrading:** tables with a composite unique key (composite primary key, multi-column UNIQUE or unique index) can get different values in those columns for the same seed, since repeated combinations are now drawn again. Everything else gives the same data as 1.3.0 unless you use the new settings.

- New strategy `correlated`: a numeric column that follows another column of the same row, as `offset + factor * source ^ exponent` plus optional `noise`, kept between optional `min` and `max`. Text sources (machine states, shifts) get a number per value with `map = "running:45,idle:5"`. Chains of correlated columns work, in any table order; loops and unknown sources are refused with a clear message. Available in plan files, the CLI and the web UI. Plans that do not use it give the same data as before.
- Web UI: `group_by` and the new `source` are chosen from a list of the table's columns instead of typed.
- Realistic relations between tables: a foreign key column takes `distribution` (`uniform`, `zipf` or `pareto`), `skew`, `parents_pct`, `min_per_parent` and `max_per_parent`, in plan files and in the web UI (**Rows per parent**). For example, a few machines send most readings, some never report, and none sends more than a limit. Rows already in the table count toward the min and max. Foreign keys without these settings give the same data as before for the same seed.
- Streams can publish to Kafka or MQTT instead of inserting into the table, to simulate live telemetry: `datafaker stream readings --to kafka://localhost:9092/telemetry`, `stream_to` in a plan file, or **Send to** on a table page (also on read-only connections, since the table is only read). Each row is one JSON message; `{column}` in a topic takes the row's value (`mqtt://localhost/plant/{machine_id}`), Kafka's `key=column` sets the message key, and MQTT takes `qos`, `retain` and TLS with `mqtts://`. Optional extras `flask-db-datafaker[kafka]` and `[mqtt]`; the Docker image includes both. CI tests them against Apache Kafka and Mosquitto.
- Data quality issues on purpose, to test pipelines and validations: duplicate rows, nulls, out of range values and invalid formats, in percent. Use `--inject-duplicates`, `--inject-nulls`, `--inject-out-of-range` and `--inject-invalid` on `fill`, `stream`, `export` and `sandbox`, a `[tables.<name>.quality]` table in a plan file (per table, or per column under `columns`), or **Data quality issues** in the web UI. Problems a database would refuse (NOT NULL, types, keys, foreign keys, CHECK constraints) are left out of inserts and SQL or SQLite exports and listed; CSV, JSON and Parquet exports take them all. With a seed, the clean data stays the same.
- Fix: composite unique keys (a composite primary key, `UNIQUE (shift, line)`, unique indexes on several columns) are respected. Generated rows no longer repeat a combination, neither among themselves nor with rows already in the table, so `fill` no longer fails on such tables. When a plan leaves too few combinations, the error names the key.

## 1.3.0

**Upgrading:** decimals written to integer columns are now rounded instead of truncated, so the same seed can give values that differ by 1 there. Some column names now get a different suggestion (e.g. `ambient_temperature` a daily cycle instead of a random walk, `machine_status` a machine state); write the old strategy in a plan file to keep it. Otherwise, plans that do not use the new settings give the same data as before.

- New strategies for data from many environments: `counter` (meters that only go up: energy, odometer, hour meter, pieces), `cycle` (values that follow the time of day of the row, as a smooth wave or a daylight curve, or any period such as a week), `state` (machine states that last a while, with weights) and `normal` (measurements around a target).
- Anomalies: `spike_pct` on `walk` (short jumps above max) and `normal` (values out of spec).
- `choice` takes weights: `A:70,B:20,C:10`. Lists without weights give the same values as before for the same seed.
- `group_by` works on `counter` and `state` too, and streams continue each meter and state from its last value in the table.
- Many more column names are recognized, in English and Spanish: energy, weather, water and air quality, agriculture, health and wearables, IT and telecom, fleets and production (`machine_status`, `fault_alarm`, `shift`, `batch`, `quality_grade`...). See *Data profiles* in the README.
- Values that would not fit a `NUMERIC(p, s)` column are kept at its largest value instead of failing the insert, and decimals written to integer columns are rounded instead of truncated.
- Read-only connections to Oracle are enforced by the database: every transaction is opened with `SET TRANSACTION READ ONLY`, so any write fails with ORA-01456 even outside datafaker's own checks. SQL Server is now the only engine where the app alone refuses writes.
- Dependabot keeps Python dependencies, GitHub Actions and the Docker base image up to date. The Docker image now runs on Python 3.15.

## 1.2.0

**Upgrading:** generated times are now in UTC. To keep the previous behavior (the computer's local time), pass `--timezone local` or set `DATAFAKER_TIMEZONE=local`.

- Random walks (`walk`) take `group_by`: one independent signal per value of another column, e.g. `group_by = "machine_id"`, each with its own starting point drawn from the seed. Plans without it behave as before. In the web UI: **Separate signal per (column)**.
- Streams continue the table instead of starting over: sensor signals resume from their last value (per group), and time series continue after the latest time already written, with times that only move forward between and within ticks.
- Generated times are in UTC by default, instead of the computer's local time. Choose the zone with `timezone` in a plan file, `--timezone` or `DATAFAKER_TIMEZONE` (`UTC`, `local` or an IANA name such as `America/Santiago`). Columns that store a zone (e.g. `timestamptz`) get it attached.
- Sandbox and SQLite export copy indexes on plain columns and composite unique keys. CHECK constraints are copied when the sandbox uses the same engine as the source. The CLI and the web UI list what was not copied (checks for another engine, expression indexes).
- SQL export for Oracle moves identity counters past the exported keys, as it already did for PostgreSQL and SQL Server.
- Fix: SQL Server tables could not be opened (SQLAlchemy cannot reflect its unique constraints; they are read from unique indexes instead).
- Fix: Oracle `NUMBER(p, s)` columns with decimals were generated as integers.
- CI runs integration tests against Oracle Database Free 23 and SQL Server 2022, like it does for PostgreSQL, MySQL and MariaDB.
- README: screenshots of the web UI.

## 1.1.0

- Web UI: **Plan file** on a table page downloads the column settings, rows, seed and language as a plan file, and loads one back.
- CI runs integration tests against real MySQL 8.4 and MariaDB 11.8, read-only connections included.
- Plan files: `datafaker plan` writes the suggested plan of some tables to a TOML file; edit it and pass it to `fill`, `stream`, `export`, `sandbox` or `tables` with `--plan` to choose each column's strategy, settings and % of NULLs, plus rows per table, seed and locale.
- `export --plan` without table names exports the tables in the plan; `export` and `sandbox` summaries give the total when tables get different row counts.
- Parquet export (`-f parquet` and in the web UI) as the optional extra `flask-db-datafaker[parquet]`: integers, decimals, dates, times and booleans keep their types; one table gives a `.parquet` file, several a zip. Without pyarrow the web UI hides the format and the CLI says what to install. The Docker image includes it.
- Issue forms, pull request template, security policy, contributing guide and code of conduct.

## 1.0.0

First release of the rewrite. The 2024 prototype never ran; this version replaces it.

- Web UI on localhost: connect to SQLite, PostgreSQL, MySQL/MariaDB, Oracle or SQL Server, inspect tables, columns and keys.
- Fake data generation with per-column strategies suggested from type and column name (English and Spanish names), including sensor signals for industrial data and time series; foreign keys reuse existing rows; unique columns are checked against the database; reproducible seed; 9 locales.
- Preview, then insert in batches inside one transaction.
- Streaming mode: N rows every X seconds in the background, with live status.
- Export without writing to the database: CSV, JSON, SQL script or SQLite file, several tables at once in foreign key order.
- Read-only connections, enforced by the database on PostgreSQL, MySQL and SQLite.
- Disposable sandbox: copy the schema into a new SQLite file or an empty database and fill that.
- CLI: `datafaker serve | tables | fill | stream | export | sandbox`.
- Packaged with uv, optional driver extras, Docker image, CI on Python 3.12 to 3.14 plus PostgreSQL integration tests.
