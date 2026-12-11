"""Command line entry point: ``datafaker`` or ``python -m datafaker``."""

from __future__ import annotations

import argparse
import sys

from datafaker.app import create_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datafaker",
        description="Start the local datafaker web UI.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Interface to bind (default: 127.0.0.1, only reachable from this machine).",
    )
    parser.add_argument("--port", type=int, default=5000, help="Port to listen on (default: 5000).")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable Flask debug mode. Never use it together with a public --host.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.debug and args.host not in {"127.0.0.1", "localhost", "::1"}:
        print("Refusing to start: --debug is only allowed on a loopback --host.", file=sys.stderr)
        return 2
    app = create_app({"DEBUG": args.debug})
    print(f"datafaker running on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=args.debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
