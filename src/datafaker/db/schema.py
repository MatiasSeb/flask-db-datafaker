"""Copy table definitions between databases using portable (generic) column types."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import (
    Column,
    Engine,
    Enum,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    Table,
    Text,
    inspect,
)

from datafaker.db.introspect import describe_table


def portable_metadata(source: Engine, names: Sequence[str]) -> MetaData:
    """Describe ``names`` from ``source`` with types any engine understands.

    Keeps columns, nullability, primary and single-column unique keys, auto-increment keys,
    and foreign keys between the given tables. Server defaults, checks, indexes and
    engine-specific types (network types, intervals...) are dropped or become TEXT.
    """
    md = MetaData()
    wanted = set(names)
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
        Table(name, md, *columns, *fks)
    return md


def clone_schema(source: Engine, target: Engine, names: Sequence[str]) -> MetaData:
    """Create the tables in ``target``. Refuses if any of them already exists there."""
    existing = set(inspect(target).get_table_names()) & set(names)
    if existing:
        raise ValueError(
            "The sandbox already has these tables: "
            + ", ".join(sorted(existing))
            + ". Use an empty database."
        )
    md = portable_metadata(source, names)
    md.create_all(target)
    return md
