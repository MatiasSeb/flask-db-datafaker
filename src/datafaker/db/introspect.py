"""Read the structure of an existing database: tables, columns, keys."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Engine, inspect


@dataclass(frozen=True)
class ForeignKeyRef:
    columns: tuple[str, ...]
    referred_table: str
    referred_columns: tuple[str, ...]


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    default: str | None
    primary_key: bool
    autoincrement: bool | str
    unique: bool
    foreign_key: str | None = None  # "table.column" when the column references another table
    length: int | None = None


@dataclass(frozen=True)
class TableInfo:
    name: str
    columns: list[ColumnInfo]
    primary_key: tuple[str, ...]
    foreign_keys: list[ForeignKeyRef] = field(default_factory=list)


def list_tables(engine: Engine) -> list[str]:
    return sorted(inspect(engine).get_table_names())


def describe_table(engine: Engine, table: str) -> TableInfo:
    insp = inspect(engine)
    if table not in insp.get_table_names():
        raise LookupError(f"Table not found: {table}")

    pk_cols = tuple(insp.get_pk_constraint(table).get("constrained_columns") or ())
    fks = [
        ForeignKeyRef(
            columns=tuple(fk["constrained_columns"]),
            referred_table=fk["referred_table"],
            referred_columns=tuple(fk["referred_columns"]),
        )
        for fk in insp.get_foreign_keys(table)
    ]
    fk_by_column = {
        col: f"{fk.referred_table}.{ref}"
        for fk in fks
        for col, ref in zip(fk.columns, fk.referred_columns, strict=False)
    }
    unique_cols = {
        uc["column_names"][0]
        for uc in insp.get_unique_constraints(table)
        if len(uc["column_names"]) == 1
    }
    # SQLite only reports inline UNIQUE columns through its automatic indexes.
    index_kw = {"include_auto_indexes": True} if engine.dialect.name == "sqlite" else {}
    unique_cols |= {
        ix["column_names"][0]
        for ix in insp.get_indexes(table, **index_kw)
        if ix.get("unique") and len(ix["column_names"]) == 1 and ix["column_names"][0]
    }

    columns = [
        ColumnInfo(
            name=col["name"],
            type=str(col["type"]),
            nullable=bool(col.get("nullable", True)),
            default=None if col.get("default") is None else str(col["default"]),
            primary_key=col["name"] in pk_cols,
            autoincrement=col.get("autoincrement", "auto"),
            unique=col["name"] in unique_cols or (len(pk_cols) == 1 and col["name"] in pk_cols),
            foreign_key=fk_by_column.get(col["name"]),
            length=getattr(col["type"], "length", None),
        )
        for col in insp.get_columns(table)
    ]
    return TableInfo(name=table, columns=columns, primary_key=pk_cols, foreign_keys=fks)
