"""Command line entry point: ``datafaker`` or ``python -m datafaker``.

``datafaker`` alone (or ``datafaker serve``) starts the web UI. ``tables``, ``fill``,
``stream``, ``export`` and ``sandbox`` do the same work from the terminal, using the
suggested plan for every column. ``plan`` writes that plan to a TOML file; edit it and pass
it back with ``--plan`` to choose how each column is filled.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from collections.abc import Iterable

from sqlalchemy import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from datafaker.db.engines import ENGINES, build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table, list_tables
from datafaker.generate.export import ExportFormat, TableRequest, export
from datafaker.generate.generator import LOCALES, GenerationError
from datafaker.generate.planfile import (
    PlanFile,
    dump_plan,
    load_plan,
    plans_or_suggestions,
    quality_or_overrides,
)
from datafaker.generate.quality import Target, quality_report
from datafaker.generate.runner import MAX_ROWS, build_generator, insert_rows
from datafaker.generate.sandbox import create_sandbox, new_sqlite_url
from datafaker.generate.sinks import make_sink
from datafaker.generate.stream import StreamError, StreamJob, run_stream

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEFAULT_DRIVERS = {spec.kind.value: spec.drivername for spec in ENGINES.values()}
URL_HELP = (
    "Database URL, e.g. postgresql://user:pass@localhost/app or sqlite:///app.db. "
    "Defaults to the DATAFAKER_URL environment variable, which keeps passwords out of "
    "your shell history."
)
PLAN_HELP = (
    "TOML plan file with per-column settings (see `datafaker plan`). Columns it does not "
    "mention keep the suggestion. Its rows, seed and locale apply unless given here."
)
DEFAULT_ROWS = 100
DEFAULT_LOCALE = "en_US"
COMMANDS = {"serve", "tables", "plan", "fill", "stream", "export", "sandbox"}
# --inject-* options: table wide data quality problems, in percent of values (or rows).
INJECT_OPTIONS = {
    "nulls": ("null_pct", "NULL values, even in NOT NULL columns when exporting to a file"),
    "duplicates": ("duplicate_pct", "rows that repeat an earlier row"),
    "out-of-range": ("out_of_range_pct", "values outside the column's usual range"),
    "invalid": ("invalid_pct", "values in the wrong format, e.g. ' text ', N/A, 12,5"),
}


def percent(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("must be between 0 and 100")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datafaker",
        description="Fill development databases with realistic fake data.",
    )
    sub = parser.add_subparsers(dest="command", metavar="command")

    serve = sub.add_parser("serve", help="Start the web UI (default).")
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="Interface to bind (default: 127.0.0.1, only reachable from this machine).",
    )
    serve.add_argument("--port", type=int, default=5000, help="Port (default: 5000).")
    serve.add_argument(
        "--debug",
        action="store_true",
        help="Enable Flask debug mode. Only allowed on a loopback --host.",
    )

    tables = sub.add_parser("tables", help="List tables, or show the plan for one table.")
    tables.add_argument("table", nargs="?", help="Show how each column of this table is filled.")
    tables.add_argument("--url", help=URL_HELP)
    tables.add_argument("--plan", help="Show the plan with this plan file applied.")

    plan = sub.add_parser(
        "plan", help="Write the suggested plan of some tables to a TOML file you can edit."
    )
    plan.add_argument("tables", nargs="*", help="Tables to include (default: all).")
    plan.add_argument("--url", help=URL_HELP)
    plan.add_argument(
        "-o", "--output", help="File to write (default: print). Existing files are kept."
    )
    plan.add_argument("-n", "--rows", type=int, help="Write this row count for every table.")

    def add_common_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--url", help=URL_HELP)
        p.add_argument("--plan", help=PLAN_HELP)
        p.add_argument("--seed", type=int, help="Same seed, same data.")
        p.add_argument(
            "--locale",
            choices=sorted(LOCALES),
            help=f"Language of the fake data (default: {DEFAULT_LOCALE}).",
        )
        p.add_argument(
            "--timezone",
            help="Zone of generated times: UTC, local or e.g. America/Santiago "
            "(default: DATAFAKER_TIMEZONE, else UTC).",
        )
        dirty = p.add_argument_group(
            "data quality issues",
            "Add problems on purpose, to test pipelines and validations. Percent of values "
            "(of rows for duplicates), for every column but the primary key; they replace the "
            "plan file's table wide values. Problems the database would refuse are left out "
            "and listed; CSV, JSON and Parquet exports take them all.",
        )
        for name, (_, help_text) in INJECT_OPTIONS.items():
            dirty.add_argument(f"--inject-{name}", type=percent, metavar="PCT", help=help_text)

    def add_generation_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("table", help="Table to fill.")
        add_common_args(p)

    fill = sub.add_parser("fill", help="Insert rows into a table, then exit.")
    add_generation_args(fill)
    fill.add_argument("-n", "--rows", type=int, help=f"Rows to insert (default: {DEFAULT_ROWS}).")
    fill.add_argument("--batch-size", type=int, default=1000, help="Rows per INSERT batch.")

    stream = sub.add_parser("stream", help="Insert rows every few seconds until Ctrl+C.")
    add_generation_args(stream)
    stream.add_argument("-n", "--rows", type=int, default=1, help="Rows per tick (default: 1).")
    stream.add_argument(
        "-i", "--interval", type=float, default=1.0, help="Seconds between ticks (default: 1)."
    )
    stream.add_argument("--ticks", type=int, help="Stop after this many ticks.")
    stream.add_argument(
        "--to",
        metavar="URL",
        help="Publish each row as JSON to Kafka or MQTT instead of inserting it, e.g. "
        "kafka://localhost:9092/telemetry or mqtt://localhost:1883/plant/{machine_id}. "
        "The database is then only read. Needs the [kafka] or [mqtt] extra.",
    )

    export = sub.add_parser(
        "export", help="Write a dataset to a file; the database is opened read-only."
    )
    export.add_argument("tables", nargs="*", help="Tables to export (see --all).")
    export.add_argument(
        "--all", action="store_true", help="Export every table (default: the plan's tables)."
    )
    add_common_args(export)
    export.add_argument("-n", "--rows", type=int, help=f"Rows per table (default: {DEFAULT_ROWS}).")
    export.add_argument(
        "-f", "--format", default="csv", choices=[f.value for f in ExportFormat], dest="fmt"
    )
    export.add_argument(
        "-o", "--output", help="Output file (default: name chosen from the tables)."
    )

    sandbox = sub.add_parser(
        "sandbox",
        help="Copy the schema into a separate database and fill that one; the source is only read.",
    )
    sandbox.add_argument("tables", nargs="*", help="Tables to copy (default: all).")
    add_common_args(sandbox)
    sandbox.add_argument(
        "--to",
        required=True,
        help="A new SQLite file path, or the URL of an EMPTY database (e.g. a throwaway "
        "Docker container).",
    )
    sandbox.add_argument(
        "-n", "--rows", type=int, help=f"Rows per table (default: {DEFAULT_ROWS})."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or (argv[0] not in COMMANDS and argv[0] not in {"-h", "--help"}):
        argv.insert(0, "serve")  # backwards compatible: `datafaker --port 8000`
    args = build_parser().parse_args(argv)
    try:
        match args.command:
            case "serve":
                return serve(args)
            case "tables":
                return cmd_tables(args)
            case "plan":
                return cmd_plan(args)
            case "fill":
                return cmd_fill(args)
            case "stream":
                return cmd_stream(args)
            case "export":
                return cmd_export(args)
            case "sandbox":
                return cmd_sandbox(args)
    except (GenerationError, StreamError, LookupError, ValueError) as exc:
        return fail(str(exc).strip("'\""))
    except ModuleNotFoundError as exc:
        return fail(
            f"Missing database driver ({exc.name}). Install the matching extra, e.g. "
            'pip install "flask-db-datafaker[postgres]".'
        )
    except SQLAlchemyError as exc:
        return fail(str(getattr(exc, "orig", None) or exc))
    return 2


def fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def serve(args: argparse.Namespace) -> int:
    from datafaker.app import create_app

    if args.debug and args.host not in LOOPBACK:
        print("Refusing to start: --debug is only allowed on a loopback --host.", file=sys.stderr)
        return 2
    app = create_app({"DEBUG": args.debug})
    print(f"datafaker running on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=args.debug)
    return 0


def resolve_url(raw: str | None) -> URL:
    raw = raw or os.environ.get("DATAFAKER_URL")
    if not raw:
        raise ValueError("No database given. Pass --url or set DATAFAKER_URL.")
    try:
        url = make_url(raw)
    except ArgumentError:
        raise ValueError("Could not parse the database URL.") from None
    if "+" not in url.drivername and url.drivername in DEFAULT_DRIVERS:
        url = url.set(drivername=DEFAULT_DRIVERS[url.drivername])
    return url


def connect(raw_url: str | None, *, read_only: bool = False) -> Engine:
    url = resolve_url(raw_url)
    if read_only and url.get_backend_name() == "sqlite" and url.database:
        url = build_sqlite_url(url.database, read_only=True)
    return make_engine(url, read_only=read_only)


def read_plan(args: argparse.Namespace) -> PlanFile | None:
    return load_plan(args.plan) if getattr(args, "plan", None) else None


def seed_and_locale(args: argparse.Namespace, plan: PlanFile | None) -> tuple[int | None, str]:
    """Command line first, then the plan file, then the defaults."""
    seed = args.seed if args.seed is not None else (plan.seed if plan else None)
    locale = args.locale or (plan.locale if plan else None) or DEFAULT_LOCALE
    return seed, locale


def timezone_for(args: argparse.Namespace, plan: PlanFile | None) -> str | None:
    """Command line first, then the plan file; None leaves DATAFAKER_TIMEZONE or UTC."""
    return getattr(args, "timezone", None) or (plan.timezone if plan else None)


def injected(args: argparse.Namespace) -> dict[str, float | None]:
    """Table wide data quality rates from the --inject-* options."""
    return {
        key: getattr(args, "inject_" + name.replace("-", "_"), None)
        for name, (key, _) in INJECT_OPTIONS.items()
    }


def print_quality(lines: Iterable[str]) -> None:
    lines = list(lines)
    if lines:
        print("Data quality issues:")
        for line in lines:
            print(f"  - {line}")


def rows_for(args: argparse.Namespace, plan: PlanFile | None, table: str) -> int:
    if args.rows is not None:
        return args.rows
    return plan.rows_for(table, DEFAULT_ROWS) if plan else DEFAULT_ROWS


def cmd_plan(args: argparse.Namespace) -> int:
    from pathlib import Path

    if args.rows is not None and args.rows < 0:
        raise ValueError("--rows cannot be negative.")
    out = Path(args.output).expanduser() if args.output else None
    if out and out.exists():
        raise ValueError(f"{out} already exists. Choose a new file name.")
    engine = connect(args.url, read_only=True)
    names = args.tables or list_tables(engine)
    if not names:
        raise ValueError("The database has no tables.")
    text = dump_plan([describe_table(engine, n) for n in names], rows=args.rows)
    if out is None:
        print(text, end="")
        return 0
    out.write_text(text, encoding="utf-8")
    print(f"Wrote the plan of {len(names)} table(s) to {out}.")
    print(f"Edit it, then use it with --plan {out}")
    return 0


def cmd_sandbox(args: argparse.Namespace) -> int:
    plan = read_plan(args)
    seed, locale = seed_and_locale(args, plan)
    rows = args.rows if args.rows is not None else DEFAULT_ROWS
    source = connect(args.url, read_only=True)
    target = resolve_url(args.to) if "://" in args.to else new_sqlite_url(args.to)
    result = create_sandbox(
        source,
        target,
        tables=args.tables,
        rows=rows,
        seed=seed,
        locale=locale,
        timezone=timezone_for(args, plan),
        # An explicit --rows applies to every table, over the plan's row counts.
        plan=_without_rows(plan) if plan and args.rows is not None else plan,
        quality_overrides=injected(args),
    )
    print(
        f"Sandbox ready with {len(result.tables)} table(s), {_rows_summary(result.rows.values())}."
    )
    if result.skipped:
        print("Not copied:")
        for note in result.skipped:
            print(f"  - {note}")
    print_quality(result.quality)
    print(f"Use it with: DATAFAKER_URL='{result.url.render_as_string(hide_password=True)}'")
    return 0


def _rows_summary(counts: Iterable[int]) -> str:
    counts = list(counts)
    if len(set(counts)) == 1:
        return f"{counts[0]:,} rows each"
    return f"{sum(counts):,} rows in total"


def _without_rows(plan: PlanFile) -> PlanFile:
    from dataclasses import replace

    return replace(plan, tables={n: replace(t, rows=None) for n, t in plan.tables.items()})


def cmd_export(args: argparse.Namespace) -> int:
    from pathlib import Path

    plan = read_plan(args)
    seed, locale = seed_and_locale(args, plan)
    engine = connect(args.url, read_only=True)
    names = list_tables(engine) if args.all else args.tables
    if not names and plan:
        names = list(plan.tables)
    if not names:
        raise ValueError("Name at least one table, use --all, or give a --plan with tables.")
    requests = []
    for n in names:
        info = describe_table(engine, n)
        requests.append(
            TableRequest(
                n,
                rows_for(args, plan, n),
                plans_or_suggestions(plan, info),
                quality_or_overrides(plan, info, injected(args)),
            )
        )
    file = export(
        engine,
        requests,
        ExportFormat(args.fmt),
        seed=seed,
        locale=locale,
        timezone=timezone_for(args, plan),
    )
    out = Path(args.output or file.filename)
    out.write_bytes(file.content)
    summary = _rows_summary(r.rows for r in requests)
    print(f"Wrote {len(names)} table(s), {summary}, to {out}.")
    print_quality(file.notes)
    return 0


def cmd_tables(args: argparse.Namespace) -> int:
    engine = connect(args.url)
    if not args.table:
        for name in list_tables(engine):
            print(name)
        return 0
    info = describe_table(engine, args.table)
    width = max(len(c.name) for c in info.columns)
    for plan in plans_or_suggestions(read_plan(args), info):
        col = plan.column
        detail = ", ".join(f"{k}={v}" for k, v in plan.params.items() if v is not None)
        if plan.null_pct:
            detail = f"{detail}, {plan.null_pct}% NULL" if detail else f"{plan.null_pct}% NULL"
        suffix = f" ({detail})" if detail else ""
        print(f"{col.name:<{width}}  {col.type:<20}  {plan.strategy}{suffix}")
    return 0


def cmd_fill(args: argparse.Namespace) -> int:
    plan = read_plan(args)
    seed, locale = seed_and_locale(args, plan)
    rows = rows_for(args, plan, args.table)
    if not 1 <= rows <= MAX_ROWS:
        raise ValueError(f"Rows must be between 1 and {MAX_ROWS:,}.")
    engine = connect(args.url)
    info = describe_table(engine, args.table)
    plans = plans_or_suggestions(plan, info)
    generator = build_generator(
        engine,
        info,
        plans,
        seed=seed,
        locale=locale,
        timezone=timezone_for(args, plan),
        quality=quality_or_overrides(plan, info, injected(args)),
    )
    result = insert_rows(engine, info, generator, rows, batch_size=args.batch_size)
    print(f"Inserted {result.inserted:,} rows into {result.table}.")
    print_quality(quality_report(generator.quality))
    return 0


def cmd_stream(args: argparse.Namespace) -> int:
    import datetime as dt

    if args.interval < 0.1:
        raise ValueError("--interval must be at least 0.1 seconds.")
    plan = read_plan(args)
    seed, locale = seed_and_locale(args, plan)
    to = args.to or (plan.stream_to(args.table) if plan else None)
    sink = make_sink(to) if to else None
    # Rows that go to a broker never touch the database: it is opened read-only.
    engine = connect(args.url, read_only=sink is not None)
    info = describe_table(engine, args.table)
    plans = plans_or_suggestions(plan, info)
    generator = build_generator(
        engine,
        info,
        plans,
        seed=seed,
        locale=locale,
        timezone=timezone_for(args, plan),
        quality=quality_or_overrides(plan, info, injected(args)),
        # Kafka and MQTT messages have no constraints: every problem fits.
        target=Target.FILE if sink else Target.DATABASE,
    )
    job = StreamJob(
        id="cli",
        connection_id="cli",
        table=info.name,
        rows_per_tick=args.rows,
        interval=args.interval,
        started_at=dt.datetime.now(),
        target=sink.target.label if sink else None,
    )
    where = f"from {info.name} to {job.target}" if sink else f"into {info.name}"
    print(f"Streaming {args.rows} row(s) {where} every {args.interval:g} s. Ctrl+C to stop.")
    worker = threading.Thread(
        target=run_stream,
        args=(engine, info, generator, job),
        kwargs={"max_ticks": args.ticks, "sink": sink},
    )
    worker.start()
    try:
        while worker.is_alive():
            worker.join(timeout=0.5)
    except KeyboardInterrupt:
        job._stop.set()
        worker.join()
    verb = "Published" if sink else "Inserted"
    print(f"{verb} {job.inserted:,} rows in {job.ticks} ticks.")
    print_quality(quality_report(generator.quality))
    if job.status == "failed":
        return fail(job.error or "stream failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
