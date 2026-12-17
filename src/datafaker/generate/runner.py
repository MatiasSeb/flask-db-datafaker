"""Database side of generation: read what the generator needs, then insert in batches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, MetaData, Table, func, select

from datafaker.db.introspect import TableInfo, composite_unique_keys, constrained_columns
from datafaker.generate.generator import GenerationError, RowGenerator
from datafaker.generate.heuristics import ColumnPlan
from datafaker.generate.quality import QualitySettings, Target

FK_SAMPLE_LIMIT = 10_000  # parent keys read per foreign key column
UNIQUE_SAMPLE_LIMIT = 200_000
MAX_ROWS = 1_000_000


@dataclass
class InsertResult:
    inserted: int
    table: str


def reflect(engine: Engine, table: str) -> Table:
    return Table(table, MetaData(), autoload_with=engine)


def build_generator(
    engine: Engine,
    info: TableInfo,
    plans: Sequence[ColumnPlan],
    *,
    seed: int | None,
    locale: str,
    fk_values_override: dict[str, list[Any]] | None = None,
    timezone: str | None = None,
    quality: QualitySettings | None = None,
    target: Target = Target.DATABASE,
) -> RowGenerator:
    """Create a generator primed with data from the database (FK targets, used keys).

    ``fk_values_override`` gives the candidate values for some FK columns instead of reading
    them from the referenced table, e.g. the keys of parent rows generated in the same export.
    ``quality`` adds data quality problems; ``target`` says whether the rows go to a
    database, which leaves out the problems its constraints would refuse, or to a file.
    """
    fk_values_override = fk_values_override or {}
    table = reflect(engine, info.name)
    fk_values: dict[str, list[Any]] = {}
    fk_counts: dict[str, dict[Any, int]] = {}
    existing_unique: dict[str, set[Any]] = {}
    # Composite unique keys made only of columns we generate: their combinations must not
    # repeat, neither among new rows nor with rows already in the table.
    generated = {p.column.name for p in plans if p.strategy != "db_default"}
    unique_keys = [k for k in composite_unique_keys(engine, info) if set(k) <= generated]
    existing_keys: dict[tuple[str, ...], set[tuple[Any, ...]]] = {}

    with engine.connect() as db:
        for key in unique_keys:
            found = db.execute(select(*[table.c[c] for c in key]).limit(UNIQUE_SAMPLE_LIMIT))
            existing_keys[key] = {tuple(r) for r in found}
        for plan in plans:
            col = plan.column
            if plan.strategy == "foreign_key" and col.name in fk_values_override:
                fk_values[col.name] = list(fk_values_override[col.name])
            elif plan.strategy == "foreign_key" and col.foreign_key:
                ref_table, ref_col = col.foreign_key.rsplit(".", 1)
                parent = reflect(engine, ref_table) if ref_table != info.name else table
                rows = db.execute(
                    select(parent.c[ref_col])
                    .distinct()
                    .where(parent.c[ref_col].is_not(None))
                    .limit(FK_SAMPLE_LIMIT)
                )
                fk_values[col.name] = [r[0] for r in rows]
                if plan.params.get("min_per_parent") or plan.params.get("max_per_parent"):
                    # Rows already in this table count toward each parent's min and max.
                    column = table.c[col.name]
                    counted = db.execute(
                        select(column, func.count()).where(column.is_not(None)).group_by(column)
                    )
                    fk_counts[col.name] = {r[0]: int(r[1]) for r in counted}
            if plan.strategy == "db_default" or not col.unique:
                continue
            column = table.c[col.name]
            if plan.strategy == "sequence":
                current = db.execute(select(func.max(column))).scalar()
                if current is not None and int(current) >= int(plan.params["start"]):
                    plan.params = {**plan.params, "start": int(current) + int(plan.params["step"])}
            existing = db.execute(
                select(column).where(column.is_not(None)).limit(UNIQUE_SAMPLE_LIMIT)
            )
            existing_unique[col.name] = {r[0] for r in existing}

    checked: frozenset[str] = frozenset()
    keep_fresh: frozenset[str] = frozenset()
    if quality is not None and not quality.is_empty() and target is Target.DATABASE:
        checked, keep_fresh = constrained_columns(engine, info)

    return RowGenerator(
        plans,
        seed=seed,
        locale=locale,
        fk_values=fk_values,
        existing_unique=existing_unique,
        timezone=timezone,
        fk_counts=fk_counts,
        unique_keys=existing_keys,
        quality=quality,
        target=target,
        checked=checked,
        keep_fresh=keep_fresh,
    )


def insert_rows(
    engine: Engine,
    info: TableInfo,
    generator: RowGenerator,
    count: int,
    *,
    batch_size: int = 1000,
    on_progress: Callable[[int], None] | None = None,
    table: Table | None = None,
) -> InsertResult:
    """Insert ``count`` generated rows in one transaction: all of them, or none."""
    if not 1 <= count <= MAX_ROWS:
        raise GenerationError(f"Rows must be between 1 and {MAX_ROWS:,}.")
    if not generator.columns:
        raise GenerationError("Every column is left to the database: nothing to generate.")
    # A known Table keeps the original column types (e.g. UUID in a SQLite copy), which
    # reflection alone would lose.
    table = table if table is not None else reflect(engine, info.name)
    done = 0
    with engine.begin() as db:
        for batch in generator.iter_batches(count, batch_size):
            db.execute(table.insert(), batch)
            done += len(batch)
            if on_progress:
                on_progress(done)
    return InsertResult(inserted=done, table=info.name)
