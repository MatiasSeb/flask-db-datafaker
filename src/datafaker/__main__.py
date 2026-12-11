"""Command line entry point: ``datafaker`` or ``python -m datafaker``.

``datafaker`` alone (or ``datafaker serve``) starts the web UI. ``tables``, ``fill`` and
``stream`` do the same work from the terminal, using the suggested plan for every column.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading

from sqlalchemy import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from datafaker.db.engines import ENGINES, build_sqlite_url, make_engine
from datafaker.db.introspect import describe_table, list_tables
from datafaker.generate.export import ExportFormat, TableRequest, export
from datafaker.generate.generator import LOCALES, GenerationError
from datafaker.generate.heuristics import suggest
from datafaker.generate.runner import MAX_ROWS, build_generator, insert_rows
from datafaker.generate.sandbox import create_sandbox, new_sqlite_url
from datafaker.generate.stream import StreamError, StreamJob, run_stream

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEFAULT_DRIVERS = {spec.kind.value: spec.drivername for spec in ENGINES.values()}
URL_HELP = (
    "Database URL, e.g. postgresql://user:pass@localhost/app or sqlite:///app.db. "
    "Defaults to the DATAFAKER_URL environment variable, which keeps passwords out of "
    "your shell history."
)
COMMANDS = {"serve", "tables", "fill", "stream", "export", "sandbox"}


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

    def add_generation_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("table", help="Table to fill.")
        p.add_argument("--url", help=URL_HELP)
        p.add_argument("--seed", type=int, help="Same seed, same data.")
        p.add_argument(
            "--locale",
            default="en_US",
            choices=sorted(LOCALES),
            help="Language of the fake data (default: en_US).",
        )

    fill = sub.add_parser("fill", help="Insert rows into a table, then exit.")
    add_generation_args(fill)
    fill.add_argument("-n", "--rows", type=int, default=100, help="Rows to insert (default: 100).")
    fill.add_argument("--batch-size", type=int, default=1000, help="Rows per INSERT batch.")

    stream = sub.add_parser("stream", help="Insert rows every few seconds until Ctrl+C.")
    add_generation_args(stream)
    stream.add_argument("-n", "--rows", type=int, default=1, help="Rows per tick (default: 1).")
    stream.add_argument(
        "-i", "--interval", type=float, default=1.0, help="Seconds between ticks (default: 1)."
    )
    stream.add_argument("--ticks", type=int, help="Stop after this many ticks.")

    export = sub.add_parser(
        "export", help="Write a dataset to a file; the database is opened read-only."
    )
    export.add_argument("tables", nargs="*", help="Tables to export (see --all).")
    export.add_argument("--all", action="store_true", help="Export every table.")
    export.add_argument("--url", help=URL_HELP)
    export.add_argument(
        "-n", "--rows", type=int, default=100, help="Rows per table (default: 100)."
    )
    export.add_argument(
        "-f", "--format", default="csv", choices=[f.value for f in ExportFormat], dest="fmt"
    )
    export.add_argument(
        "-o", "--output", help="Output file (default: name chosen from the tables)."
    )
    export.add_argument("--seed", type=int, help="Same seed, same data.")
    export.add_argument("--locale", default="en_US", choices=sorted(LOCALES))

    sandbox = sub.add_parser(
        "sandbox",
        help="Copy the schema into a separate database and fill that one; the source is only read.",
    )
    sandbox.add_argument("tables", nargs="*", help="Tables to copy (default: all).")
    sandbox.add_argument("--url", help=URL_HELP)
    sandbox.add_argument(
        "--to",
        required=True,
        help="A new SQLite file path, or the URL of an EMPTY database (e.g. a throwaway "
        "Docker container).",
    )
    sandbox.add_argument("-n", "--rows", type=int, default=100, help="Rows per table.")
    sandbox.add_argument("--seed", type=int, help="Same seed, same data.")
    sandbox.add_argument("--locale", default="en_US", choices=sorted(LOCALES))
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


def cmd_sandbox(args: argparse.Namespace) -> int:
    source = connect(args.url, read_only=True)
    target = resolve_url(args.to) if "://" in args.to else new_sqlite_url(args.to)
    result = create_sandbox(
        source, target, tables=args.tables, rows=args.rows, seed=args.seed, locale=args.locale
    )
    print(f"Sandbox ready with {len(result.tables)} table(s), {args.rows:,} rows each.")
    print(f"Use it with: DATAFAKER_URL='{result.url.render_as_string(hide_password=True)}'")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from pathlib import Path

    engine = connect(args.url, read_only=True)
    names = list_tables(engine) if args.all else args.tables
    if not names:
        raise ValueError("Name at least one table, or use --all.")
    file = export(
        engine,
        [TableRequest(n, args.rows) for n in names],
        ExportFormat(args.fmt),
        seed=args.seed,
        locale=args.locale,
    )
    out = Path(args.output or file.filename)
    out.write_bytes(file.content)
    print(f"Wrote {len(names)} table(s), {args.rows:,} rows each, to {out}.")
    return 0


def cmd_tables(args: argparse.Namespace) -> int:
    engine = connect(args.url)
    if not args.table:
        for name in list_tables(engine):
            print(name)
        return 0
    info = describe_table(engine, args.table)
    width = max(len(c.name) for c in info.columns)
    for col in info.columns:
        plan = suggest(col)
        detail = ", ".join(f"{k}={v}" for k, v in plan.params.items())
        suffix = f" ({detail})" if detail else ""
        print(f"{col.name:<{width}}  {col.type:<20}  {plan.strategy}{suffix}")
    return 0


def cmd_fill(args: argparse.Namespace) -> int:
    if not 1 <= args.rows <= MAX_ROWS:
        raise ValueError(f"--rows must be between 1 and {MAX_ROWS:,}.")
    engine = connect(args.url)
    info = describe_table(engine, args.table)
    plans = [suggest(c) for c in info.columns]
    generator = build_generator(engine, info, plans, seed=args.seed, locale=args.locale)
    result = insert_rows(engine, info, generator, args.rows, batch_size=args.batch_size)
    print(f"Inserted {result.inserted:,} rows into {result.table}.")
    return 0


def cmd_stream(args: argparse.Namespace) -> int:
    import datetime as dt

    if args.interval < 0.1:
        raise ValueError("--interval must be at least 0.1 seconds.")
    engine = connect(args.url)
    info = describe_table(engine, args.table)
    plans = [suggest(c) for c in info.columns]
    generator = build_generator(engine, info, plans, seed=args.seed, locale=args.locale)
    job = StreamJob(
        id="cli",
        connection_id="cli",
        table=info.name,
        rows_per_tick=args.rows,
        interval=args.interval,
        started_at=dt.datetime.now(),
    )
    print(
        f"Streaming {args.rows} row(s) into {info.name} every {args.interval:g} s. Ctrl+C to stop."
    )
    worker = threading.Thread(
        target=run_stream, args=(engine, info, generator, job), kwargs={"max_ticks": args.ticks}
    )
    worker.start()
    try:
        while worker.is_alive():
            worker.join(timeout=0.5)
    except KeyboardInterrupt:
        job._stop.set()
        worker.join()
    print(f"Inserted {job.inserted:,} rows in {job.ticks} ticks.")
    if job.status == "failed":
        return fail(job.error or "stream failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
