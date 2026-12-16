"""Copy table definitions between databases using portable (generic) column types."""

from __future__ import annotations

import re
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Engine,
    Enum,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    exc,
    inspect,
)
from sqlalchemy.engine.reflection import Inspector

from datafaker.db.introspect import describe_table


@dataclass
class SchemaCopy:
    metadata: MetaData
    skipped: list[str] = field(default_factory=list)  # what could not be copied, and why


def portable_metadata(
    source: Engine, names: Sequence[str], target_dialect: str | None = None
) -> SchemaCopy:
    """Describe ``names`` from ``source`` with types any engine understands.

    Keeps columns, nullability, primary and unique keys, auto-increment keys, indexes on
    plain columns and foreign keys between the given tables. CHECK constraints are SQL
    written for the source engine, so they are kept only when ``target_dialect`` is the
    same engine. Server defaults, expression indexes and engine-specific types (network
    types, intervals...) are dropped or become TEXT. ``skipped`` says what was left out.
    """
    with warnings.catch_warnings():
        # Expression indexes are reported in ``skipped`` instead (see _indexes).
        warnings.filterwarnings("ignore", message=".*expression-based index")
        return _copy(source, names, target_dialect)


def _copy(source: Engine, names: Sequence[str], target_dialect: str | None) -> SchemaCopy:
    md = MetaData()
    skipped: list[str] = []
    wanted = set(names)
    insp = inspect(source)
    same_engine = target_dialect == source.dialect.name
    index_names: set[str] = set()
    for name in names:
        info = describe_table(source, name)
        by_name = {c.name: c for c in info.columns}
        reflected = Table(name, MetaData(), autoload_with=source)
        columns = []
        for col in reflected.columns:
            meta = by_name[col.name]
            try:
                col_type = col.type.as_generic()
            except NotImplementedError:
                col_type = Text()
            if getattr(col_type, "collation", None):
                # Collations are engine specific (utf8mb4_bin means nothing to SQLite).
                col_type = col_type.copy()
                col_type.collation = None
            if isinstance(col.type, Enum):
                # PostgreSQL needs a named type; others render it as VARCHAR + CHECK.
                col_type = Enum(*col.type.enums, name=col.type.name or f"{name}_{col.name}_enum")
            if meta.generated_by_db:
                # SQLite only auto-assigns keys for a column declared exactly INTEGER PRIMARY KEY.
                col_type = col_type.with_variant(Integer(), "sqlite")
            columns.append(
                Column(
                    col.name,
                    col_type,
                    primary_key=col.primary_key,
                    nullable=col.nullable,
                    unique=meta.unique and not col.primary_key,
                    autoincrement=meta.generated_by_db,
                )
            )
        fks = [
            ForeignKeyConstraint(
                list(fk.columns), [f"{fk.referred_table}.{c}" for c in fk.referred_columns]
            )
            for fk in info.foreign_keys
            if fk.referred_table in wanted
        ]
        single_unique = {c.name for c in info.columns if c.unique}
        uniques = [
            UniqueConstraint(*uc["column_names"])
            for uc in _unique_constraints(insp, name)
            if len(uc["column_names"]) > 1
        ]
        unique_sets = {tuple(uc["column_names"]) for uc in _unique_constraints(insp, name)}
        checks = _checks(insp, name, same_engine, skipped)
        table = Table(name, md, *columns, *fks, *uniques, *checks)
        for ix in _indexes(insp, name, skipped):
            cols = tuple(ix["column_names"])
            if ix.get("unique") and (cols in unique_sets or cols == info.primary_key):
                continue  # already created as a key
            if ix.get("unique") and len(cols) == 1 and cols[0] in single_unique:
                continue
            if target_dialect in {"mysql", "mariadb"} and _needs_prefix(table, cols, same_engine):
                skipped.append(
                    f"{name}: index {ix['name']} (MySQL cannot index a text column without a"
                    " prefix length)"
                )
                continue
            # Index names are per database in SQLite and PostgreSQL, per table in MySQL.
            ix_name = ix["name"] if ix["name"] not in index_names else f"{name}_{ix['name']}"
            index_names.add(ix_name)
            options = ix.get("dialect_options", {}) if same_engine else {}
            Index(ix_name, *(table.c[c] for c in cols), unique=bool(ix.get("unique")), **options)
    return SchemaCopy(md, skipped)


def _unique_constraints(insp: Inspector, table: str) -> list[dict]:
    try:
        return insp.get_unique_constraints(table)
    except NotImplementedError:
        return []  # SQL Server: they show up as unique indexes, copied below


def _checks(insp: Inspector, table: str, same_engine: bool, skipped: list[str]) -> list:
    try:
        found = insp.get_check_constraints(table)
    except NotImplementedError:
        return []
    if not same_engine:
        skipped.extend(
            f"{table}: CHECK ({ck['sqltext']}) (written for {_label(insp.dialect.name)};"
            " checks are copied only into the same engine)"
            for ck in found
        )
        return []
    return [CheckConstraint(ck["sqltext"], name=ck.get("name")) for ck in found]


def _indexes(insp: Inspector, table: str, skipped: list[str]) -> list[dict]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", exc.SAWarning)
        found = insp.get_indexes(table)
    for w in caught:
        # SQLite and others warn instead of returning expression indexes.
        match = re.search(r"index (\S+)$", str(w.message))
        name = match.group(1) if match else "?"
        skipped.append(f"{table}: index {name} (an expression index)")
    kept = []
    for ix in found:
        if ix.get("duplicates_constraint"):
            continue  # MySQL reports unique constraints as indexes too
        if None in ix["column_names"] or ix.get("expressions"):
            skipped.append(f"{table}: index {ix['name']} (an expression index)")
            continue
        kept.append(ix)
    return kept


_LABELS = {
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "mariadb": "MariaDB",
    "sqlite": "SQLite",
    "mssql": "SQL Server",
    "oracle": "Oracle",
}


def _label(dialect: str) -> str:
    return _LABELS.get(dialect, dialect)


def _needs_prefix(table: Table, cols: tuple[str, ...], same_engine: bool) -> bool:
    if same_engine:
        return False  # the source's own prefix lengths travel in dialect_options
    return any(isinstance(table.c[c].type, Text | LargeBinary | JSON) for c in cols)


def clone_schema(source: Engine, target: Engine, names: Sequence[str]) -> SchemaCopy:
    """Create the tables in ``target``. Refuses if any of them already exists there."""
    existing = set(inspect(target).get_table_names()) & set(names)
    if existing:
        raise ValueError(
            "The sandbox already has these tables: "
            + ", ".join(sorted(existing))
            + ". Use an empty database."
        )
    copy = portable_metadata(source, names, target.dialect.name)
    copy.metadata.create_all(target)
    return copy
