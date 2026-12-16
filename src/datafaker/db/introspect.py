"""Read the structure of an existing database: tables, columns, keys."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum

from sqlalchemy import Engine, inspect, text, types
from sqlalchemy.engine.reflection import Inspector


class Category(StrEnum):
    """Coarse family of a column type, used to choose how to generate values."""

    INTEGER = "integer"
    FLOAT = "float"
    DECIMAL = "decimal"
    STRING = "string"
    TEXT = "text"
    BOOLEAN = "boolean"
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"
    UUID = "uuid"
    JSON = "json"
    BINARY = "binary"
    ENUM = "enum"
    OTHER = "other"


def categorize(sa_type: types.TypeEngine) -> Category:
    # Order matters: Enum subclasses String, Boolean subclasses Integer in some dialects.
    if (
        isinstance(sa_type, types.Numeric)
        and not isinstance(sa_type, types.Float)
        and getattr(sa_type, "scale", None)
    ):
        # Oracle's NUMBER is both Numeric and Integer: NUMBER(7, 2) holds decimals.
        return Category.DECIMAL
    checks: list[tuple[type, Category]] = [
        (types.Enum, Category.ENUM),
        (types.Boolean, Category.BOOLEAN),
        (types.Uuid, Category.UUID),
        (types.JSON, Category.JSON),
        (types.Integer, Category.INTEGER),
        (types.Float, Category.FLOAT),
        (types.Numeric, Category.DECIMAL),
        (types.DateTime, Category.DATETIME),
        (types.Date, Category.DATE),
        (types.Time, Category.TIME),
        (types.Text, Category.TEXT),
        (types.String, Category.STRING),
        (types.LargeBinary, Category.BINARY),
        (types._Binary, Category.BINARY),
    ]
    for cls, cat in checks:
        if isinstance(sa_type, cls):
            if cat is Category.STRING and getattr(sa_type, "length", None) is None:
                return Category.TEXT
            return cat
    name = type(sa_type).__name__.upper()
    if "UUID" in name or "UNIQUEIDENTIFIER" in name:
        return Category.UUID
    if name in {"INET", "CIDR", "MACADDR", "MACADDR8", "CITEXT"}:
        return Category.TEXT
    if "BIT" in name:
        return Category.BOOLEAN
    return Category.OTHER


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
    category: Category = Category.OTHER
    precision: int | None = None
    scale: int | None = None
    enum_values: tuple[str, ...] = ()
    json_text: bool = False  # text that must hold valid JSON, e.g. a MariaDB JSON column
    timezone: bool = False  # a date and time that stores its zone, e.g. timestamptz

    @property
    def generated_by_db(self) -> bool:
        """True for auto-incrementing integer primary keys (serial, identity, AUTO_INCREMENT)."""
        return (
            self.primary_key
            and self.category is Category.INTEGER
            and self.autoincrement in (True, "auto")
        )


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
        for uc in unique_constraints(insp, table)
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
            category=categorize(col["type"]),
            precision=getattr(col["type"], "precision", None),
            scale=getattr(col["type"], "scale", None),
            enum_values=tuple(getattr(col["type"], "enums", None) or ()),
            timezone=bool(getattr(col["type"], "timezone", False)),
        )
        for col in insp.get_columns(table)
    ]
    json_text = (
        _json_valid_columns(_check_clauses(engine, insp, table))
        if engine.dialect.name in {"mysql", "mariadb"}
        else set()
    )
    if json_text:
        # MariaDB stores JSON as LONGTEXT with CHECK (json_valid(col)): it reflects as text.
        columns = [
            _replace(c, json_text=True)
            if c.name in json_text and c.category in {Category.TEXT, Category.STRING}
            else c
            for c in columns
        ]
    if len(pk_cols) != 1:
        # Only a single-column integer PK can be an auto-increment key.
        columns = [c if not c.primary_key else _replace(c, autoincrement=False) for c in columns]
    return TableInfo(name=table, columns=columns, primary_key=pk_cols, foreign_keys=fks)


def constrained_columns(engine: Engine, info: TableInfo) -> tuple[frozenset[str], frozenset[str]]:
    """Columns named in a CHECK constraint, and columns of composite unique keys.

    Composite keys are a composite primary key, unique constraints and unique indexes on
    more than one column: a copy of a row must not repeat them.
    """
    insp = inspect(engine)
    clauses = _check_clauses(engine, insp, info.name)
    checked = {
        c.name
        for c in info.columns
        if any(re.search(rf"(?<![\w$]){re.escape(c.name)}(?![\w$])", cl, re.I) for cl in clauses)
    }
    composite = {name for key in composite_unique_keys(engine, info) for name in key}
    return frozenset(checked), frozenset(composite)


def composite_unique_keys(engine: Engine, info: TableInfo) -> list[tuple[str, ...]]:
    """Keys of more than one column whose combination must not repeat.

    A composite primary key, unique constraints and unique indexes on plain columns.
    """
    insp = inspect(engine)
    groups: list[list[str | None]] = [list(info.primary_key)]
    groups += [uc["column_names"] for uc in unique_constraints(insp, info.name)]
    groups += [ix["column_names"] for ix in insp.get_indexes(info.name) if ix.get("unique")]
    keys: list[tuple[str, ...]] = []
    for names in groups:
        if len(names) < 2 or not all(names):  # one column, or an expression index
            continue
        key = tuple(str(n) for n in names)
        if key not in keys:
            keys.append(key)
    return keys


_JSON_VALID = re.compile(r"json_valid\(\s*`?([^`)\s]+)`?\s*\)", re.IGNORECASE)


def unique_constraints(insp: Inspector, table: str) -> list[dict]:
    """The table's unique constraints, or none where the dialect cannot reflect them.

    SQL Server reports them only as unique indexes, which callers read separately.
    """
    try:
        return insp.get_unique_constraints(table)
    except NotImplementedError:
        return []


def _check_clauses(engine: Engine, insp: Inspector, table: str) -> list[str]:
    """SQL text of the table's CHECK constraints, including MariaDB's column checks."""
    try:
        clauses = [ck.get("sqltext") or "" for ck in insp.get_check_constraints(table)]
    except NotImplementedError:
        clauses = []
    if getattr(engine.dialect, "is_mariadb", False):
        # SHOW CREATE TABLE puts a JSON column's CHECK on the column's own line, where
        # SQLAlchemy's reflection does not look; information_schema lists every check.
        query = text(
            "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
            " WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = :table"
        )
        with engine.connect() as conn:
            clauses += [row[0] or "" for row in conn.execute(query, {"table": table})]
    return clauses


def _json_valid_columns(clauses: Iterable[str]) -> set[str]:
    return {m.group(1) for clause in clauses for m in _JSON_VALID.finditer(clause)}


def _replace(col: ColumnInfo, **changes: object) -> ColumnInfo:
    return replace(col, **changes)
