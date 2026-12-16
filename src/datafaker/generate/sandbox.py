"""Disposable sandbox: copy a schema into a separate database and fill that one instead.

The source database is only read. The sandbox is either a new SQLite file or an empty
database the user points to (for example a throwaway PostgreSQL container).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import URL, Engine

from datafaker.db.engines import make_engine
from datafaker.db.introspect import describe_table, list_tables
from datafaker.db.schema import clone_schema
from datafaker.generate.export import order_by_dependencies
from datafaker.generate.generator import GenerationError
from datafaker.generate.planfile import PlanFile, plans_or_suggestions, quality_or_overrides
from datafaker.generate.quality import quality_report
from datafaker.generate.runner import MAX_ROWS, build_generator, insert_rows


@dataclass
class SandboxResult:
    url: URL
    tables: list[str]
    rows: dict[str, int]
    skipped: list[str] = field(default_factory=list)  # parts of the schema not copied
    quality: list[str] = field(default_factory=list)  # data quality problems added or left out


def new_sqlite_url(path: str | Path) -> URL:
    """URL for a sandbox file that must not exist yet (we never overwrite files)."""
    file = Path(path).expanduser().resolve()
    if file.exists():
        raise GenerationError(f"{file} already exists. Choose a new file name.")
    if not file.parent.is_dir():
        raise GenerationError(f"Folder not found: {file.parent}")
    return URL.create("sqlite", database=str(file))


def create_sandbox(
    source: Engine,
    target_url: URL,
    *,
    tables: Sequence[str] | None = None,
    rows: int = 100,
    seed: int | None = None,
    locale: str = "en_US",
    plan: PlanFile | None = None,
    timezone: str | None = None,
    quality_overrides: dict[str, float | None] | None = None,
) -> SandboxResult:
    """``rows`` per table, unless ``plan`` sets another number for a table.

    Data quality problems come from the plan's ``quality`` tables, with the table wide
    rates of ``quality_overrides`` (e.g. ``{"null_pct": 2}``) on top for every table.
    """
    if not 0 <= rows <= MAX_ROWS:
        raise GenerationError(f"Rows must be between 0 and {MAX_ROWS:,}.")
    if target_url.render_as_string() == source.url.render_as_string():
        raise GenerationError("The sandbox must be a different database from the source.")
    names = list(tables) if tables else list_tables(source)
    if not names:
        raise GenerationError("The source database has no tables to copy.")
    ordered = order_by_dependencies(source, names)
    per_table = {name: plan.rows_for(name, rows) if plan else rows for name in ordered}
    too_many = [name for name, n in per_table.items() if n > MAX_ROWS]
    if too_many:
        raise GenerationError(
            f"Rows must be at most {MAX_ROWS:,} per table: {', '.join(too_many)}."
        )
    # Plans come from the source, whose column types are richer than the copy's. They are
    # built before the copy exists, so a mistake in a plan file leaves nothing behind.
    infos = {name: describe_table(source, name) for name in ordered}
    plans = {name: plans_or_suggestions(plan, info) for name, info in infos.items()}
    quality = {
        name: quality_or_overrides(plan, info, quality_overrides) for name, info in infos.items()
    }
    notes: list[str] = []

    target = make_engine(target_url)
    try:
        try:
            copy = clone_schema(source, target, ordered)
        except ValueError as exc:
            raise GenerationError(str(exc)) from None
        counts: dict[str, int] = {}
        for i, name in enumerate(ordered):
            if per_table[name] == 0:
                counts[name] = 0
                continue
            info = infos[name]
            gen = build_generator(
                target,
                info,
                plans[name],
                seed=None if seed is None else seed + i,
                locale=locale,
                timezone=timezone,
                quality=quality[name],
            )
            counts[name] = insert_rows(
                target, info, gen, per_table[name], table=copy.metadata.tables[name]
            ).inserted
            notes += quality_report(gen.quality, name)
    finally:
        target.dispose()
    return SandboxResult(
        url=target_url, tables=ordered, rows=counts, skipped=copy.skipped, quality=notes
    )
