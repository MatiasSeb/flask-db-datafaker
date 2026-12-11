# Changelog

## Unreleased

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
