"""Data quality issues on purpose: nulls, duplicates, out of range and badly formatted values.

Generated data is clean by default. Pipelines, validations and dashboards also have to cope
with dirty data, so a table can ask for a share of problems on top of its plan::

    [tables.readings.quality]
    duplicate_pct = 1            # rows that repeat an earlier row
    null_pct = 2                 # values left empty, in every column but the primary key
    out_of_range_pct = 1         # values outside the column's usual range
    invalid_pct = 0.5            # values in the wrong format

    [tables.readings.quality.columns.temperature]
    out_of_range_pct = 5         # this column only; the table's values still apply elsewhere

Problems are drawn from their own random generator, so the same seed gives the same clean
data with or without them, and the same problems on top.

Where the rows go decides what is possible. A database (fill, stream, sandbox, SQL and
SQLite exports) refuses values that break its constraints, so those problems are left out
there and listed in :attr:`QualityInjector.skipped`: NULL in NOT NULL columns, text in
number or date columns, values in unique, foreign key or CHECK columns, and copies of
unique or primary key values (a duplicate row then gets its own key). CSV, JSON and Parquet
files take every problem, including exact duplicate rows and references to missing parents.
"""

from __future__ import annotations

import datetime as dt
import random
import re
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from typing import Any

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.heuristics import ColumnPlan

COLUMN_ISSUES = ("null_pct", "out_of_range_pct", "invalid_pct")
TABLE_ISSUES = ("duplicate_pct", *COLUMN_ISSUES)
ISSUE_LABELS = {
    "duplicate_pct": "duplicate rows",
    "null_pct": "nulls",
    "out_of_range_pct": "out of range values",
    "invalid_pct": "invalid formats",
}
# Earlier rows a duplicate can copy: recent ones, like a message sent twice.
DUPLICATE_POOL = 200
NUMERIC = {Category.INTEGER, Category.FLOAT, Category.DECIMAL}
TEXTUAL = {Category.STRING, Category.TEXT}
# Strategies whose usual range is [min, max].
RANGED = {"int_range", "float_range", "walk", "cycle"}
# Placeholders people and systems write instead of a value.
PLACEHOLDERS = ("N/A", "null", "-", "?", "#N/A", "none", "TBD", "0000")


DB_ONLY = " *"  # marks problems that a CSV, JSON or Parquet file would take


FILE_HINT = "the database would refuse the ones left out; CSV, JSON and Parquet exports take them"


class QualityError(ValueError):
    """Settings for data quality issues that cannot be used."""


class Target(StrEnum):
    """Where generated rows go: a database checks constraints, a plain file does not."""

    DATABASE = "database"
    FILE = "file"


@dataclass
class IssueRates:
    """Share of values (percent, 0 to 100) that get each problem; None: not set here."""

    null_pct: float | None = None
    out_of_range_pct: float | None = None
    invalid_pct: float | None = None

    def get(self, issue: str) -> float | None:
        return getattr(self, issue)

    def is_empty(self) -> bool:
        return not any(self.get(k) for k in COLUMN_ISSUES)


@dataclass
class QualitySettings:
    """Problems for one table: table wide rates, and per column rates that win over them."""

    duplicate_pct: float = 0
    rates: IssueRates = field(default_factory=IssueRates)  # every column but the primary key
    columns: dict[str, IssueRates] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return (
            not self.duplicate_pct
            and self.rates.is_empty()
            and not any(not r.is_empty() for r in self.columns.values())
        )

    def with_table_rates(self, **rates: float | None) -> QualitySettings:
        """These settings with some table wide rates replaced (None keeps the current one)."""
        dup = rates.pop("duplicate_pct", None)
        table = replace(self.rates, **{k: v for k, v in rates.items() if v is not None})
        return replace(
            self,
            duplicate_pct=self.duplicate_pct if dup is None else dup,
            rates=table,
            columns=dict(self.columns),
        )


def check_pct(value: object, where: str) -> float:
    """A percentage from a plan file or a form: a number from 0 to 100."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise QualityError(f"{where} must be a number between 0 and 100.")
    if not 0 <= value <= 100:
        raise QualityError(f"{where} must be between 0 and 100.")
    return float(value)


def parse_quality(raw: object, where: str) -> QualitySettings:
    """Read a ``[tables.<name>.quality]`` table of a plan file."""
    if not isinstance(raw, dict):
        raise QualityError(f"{where} must be a table.")
    allowed = {*TABLE_ISSUES, "columns"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise QualityError(
            f"{where}: unexpected {', '.join(unknown)}. Allowed here: {', '.join(sorted(allowed))}."
        )
    settings = QualitySettings()
    if "duplicate_pct" in raw:
        settings.duplicate_pct = check_pct(raw["duplicate_pct"], f"{where}: duplicate_pct")
    settings.rates = _parse_rates(raw, where)
    columns = raw.get("columns", {})
    if not isinstance(columns, dict):
        raise QualityError(f"{where}.columns must be a table.")
    for name, col in columns.items():
        col_where = f"{where}.columns.{name}"
        if not isinstance(col, dict):
            raise QualityError(f"{col_where} must be a table.")
        unknown = sorted(set(col) - set(COLUMN_ISSUES))
        if unknown:
            raise QualityError(
                f"{col_where}: unexpected {', '.join(unknown)}. "
                f"Allowed here: {', '.join(COLUMN_ISSUES)}."
            )
        settings.columns[name] = _parse_rates(col, col_where)
    return settings


def _parse_rates(raw: dict[str, object], where: str) -> IssueRates:
    return IssueRates(**{k: check_pct(raw[k], f"{where}: {k}") for k in COLUMN_ISSUES if k in raw})


def dump_quality(
    table_key: str, settings: QualitySettings, key: Callable[[str], str] = str
) -> list[str]:
    """TOML lines for these settings, under ``[tables.<table_key>.quality]``.

    ``key`` writes a column name as a TOML key (quoted when it needs to be).
    """
    lines = ["", f"[tables.{table_key}.quality]"]
    if settings.duplicate_pct:
        lines.append(f"duplicate_pct = {_num(settings.duplicate_pct)}")
    for issue in COLUMN_ISSUES:
        value = settings.rates.get(issue)
        if value is not None:
            lines.append(f"{issue} = {_num(value)}")
    for name, rates in settings.columns.items():
        lines += ["", f"[tables.{table_key}.quality.columns.{key(name)}]"]
        lines += [
            f"{issue} = {_num(rates.get(issue))}"
            for issue in COLUMN_ISSUES
            if rates.get(issue) is not None
        ]
    return lines


def _num(value: float | None) -> str:
    value = float(value or 0)
    return str(int(value)) if value.is_integer() else repr(value)


# -- injecting ---------------------------------------------------------------------------


@dataclass
class _ColumnRule:
    plan: ColumnPlan
    rates: dict[str, float]


class QualityInjector:
    """Adds the problems of :class:`QualitySettings` to rows produced by a generator.

    ``checked`` names columns that appear in a CHECK constraint, and ``keep_fresh`` columns
    of composite primary keys or unique constraints; both matter only for a database.
    """

    def __init__(
        self,
        settings: QualitySettings,
        plans: Sequence[ColumnPlan],
        *,
        target: Target = Target.DATABASE,
        seed: int | None = None,
        checked: Iterable[str] = (),
        keep_fresh: Iterable[str] = (),
        fk_values: dict[str, list[Any]] | None = None,
    ) -> None:
        self.settings = settings
        self.target = target
        self.rng = random.Random(f"{seed}|quality") if seed is not None else random.Random()  # noqa: S311
        self.checked = set(checked)
        self.fk_values = fk_values or {}
        self.skipped: list[str] = []
        self.file_would_take = False  # some of the skipped problems fit in a plain file
        self.counts: Counter[str] = Counter()
        self._pool: list[dict[str, Any]] = []
        by_name = {p.column.name: p for p in plans}
        unknown = sorted(set(settings.columns) - set(by_name))
        if unknown:
            raise QualityError(f"Data quality settings name unknown columns: {', '.join(unknown)}.")
        self.fresh = {
            p.column.name
            for p in plans
            if p.column.unique or p.column.primary_key or p.column.name in set(keep_fresh)
        }
        self.duplicate_pct = settings.duplicate_pct
        if self.duplicate_pct and target is Target.DATABASE and self.fresh == set(by_name):
            self.skipped.append(
                "duplicate rows: every generated column is a key or unique, so a copy would "
                "have nothing in common with the original"
            )
            self.duplicate_pct = 0
        self.rules: list[_ColumnRule] = []
        for plan in plans:
            rates = self._rates_for(plan)
            if rates:
                self.rules.append(_ColumnRule(plan, rates))

    @property
    def active(self) -> bool:
        return bool(self.duplicate_pct or self.rules)

    def _rates_for(self, plan: ColumnPlan) -> dict[str, float]:
        col = plan.column
        own = self.settings.columns.get(col.name)
        out: dict[str, float] = {}
        for issue in COLUMN_ISSUES:
            value = own.get(issue) if own else None
            explicit = value is not None
            if value is None:
                # Table wide rates leave the primary key alone: it identifies the row.
                value = None if col.primary_key else self.settings.rates.get(issue)
            if not value:
                continue
            reason = self._not_possible(issue, plan)
            if reason:
                # Only mention it when the user asked for it in this column by name, or
                # when a file could hold it but the database cannot.
                db_only = reason.endswith(DB_ONLY)
                if explicit or db_only:
                    self.file_would_take |= db_only
                    self._skip(issue, col.name, reason.removesuffix(DB_ONLY))
                continue
            out[issue] = value
        return out

    def _skip(self, issue: str, column: str, reason: str) -> None:
        """Group skipped problems by reason, so a table wide rate gives one line."""
        label = f"{ISSUE_LABELS[issue]} not added to "
        for i, note in enumerate(self.skipped):
            if note.startswith(label) and note.endswith(f" ({reason})"):
                columns = note[len(label) : -len(reason) - 3]
                self.skipped[i] = f"{label}{columns}, {column} ({reason})"
                return
        self.skipped.append(f"{label}{column} ({reason})")

    @staticmethod
    def _never(issue: str, col: ColumnInfo) -> bool:
        """Problems that a column of this kind cannot have, wherever the rows go."""
        if issue == "out_of_range_pct":
            return col.category not in NUMERIC | TEXTUAL | {
                Category.DATE,
                Category.DATETIME,
                Category.ENUM,
            }
        if issue == "invalid_pct":
            return col.category in {Category.BINARY, Category.JSON, Category.OTHER}
        return False

    def _not_possible(self, issue: str, plan: ColumnPlan) -> str:
        """Why this problem cannot go into this column, or ''."""
        col = plan.column
        if plan.strategy == "db_default":
            return "left to the database"
        if self._never(issue, col):
            return f"not available for {col.type} columns"
        if issue == "out_of_range_pct" and col.category in TEXTUAL and plan.strategy != "choice":
            return "only text columns filled with a list of values have a range"
        if self.target is Target.FILE:
            return ""
        db_only = DB_ONLY
        if issue == "null_pct":
            return "" if col.nullable else f"NOT NULL{db_only}"
        if col.name in self.fresh:
            return f"unique or key{db_only}"
        if col.foreign_key:
            return f"foreign key{db_only}"
        if col.name in self.checked:
            return f"CHECK constraint{db_only}"
        if col.json_text:
            return f"must hold valid JSON{db_only}"
        if issue == "out_of_range_pct" and col.category is Category.ENUM:
            return f"enum{db_only}"
        if issue == "invalid_pct" and col.category not in TEXTUAL:
            return f"{col.type} column{db_only}"
        return ""

    def apply(self, rows: list[dict[str, Any]], *, now: dt.datetime) -> list[dict[str, Any]]:
        """Add the problems to ``rows`` in place, and return them."""
        for i, row in enumerate(rows):
            if self.duplicate_pct and self._pool and self._hit(self.duplicate_pct):
                original = self.rng.choice(self._pool)
                copy = dict(original)
                if self.target is Target.DATABASE:
                    copy.update({k: row[k] for k in self.fresh if k in row})
                rows[i] = copy
                self.counts["duplicate_pct"] += 1
            else:
                for rule in self.rules:
                    self._dirty(row, rule, now)
            self._pool.append(rows[i])
            if len(self._pool) > DUPLICATE_POOL:
                self._pool.pop(0)
        return rows

    def summary(self) -> str:
        """E.g. ``3 duplicate rows, 12 nulls``; '' when nothing was added."""
        return ", ".join(
            f"{self.counts[k]:,} {ISSUE_LABELS[k]}" for k in TABLE_ISSUES if self.counts[k]
        )

    def _hit(self, pct: float) -> bool:
        return self.rng.uniform(0, 100) < pct

    def _dirty(self, row: dict[str, Any], rule: _ColumnRule, now: dt.datetime) -> None:
        name = rule.plan.column.name
        for issue, pct in rule.rates.items():
            if not self._hit(pct):
                continue
            match issue:
                case "null_pct":
                    value = None
                case "out_of_range_pct":
                    value = self._out_of_range(rule.plan, row.get(name), now)
                case _:
                    value = self._invalid(rule.plan.column, row.get(name))
            if value is _SKIP:
                continue
            row[name] = value
            self.counts[issue] += 1
            return  # one problem per value

    # -- values ----------------------------------------------------------------------

    def _out_of_range(self, plan: ColumnPlan, value: Any, now: dt.datetime) -> Any:
        col = plan.column
        if col.category in {Category.DATE, Category.DATETIME}:
            return self._odd_time(col, value, now)
        if col.category in TEXTUAL or col.category is Category.ENUM:
            return _fit(col, self.rng.choice(("UNKNOWN", "other", "OUT_OF_RANGE")))
        if col.foreign_key:
            return self._orphan(col)
        number = self._odd_number(plan, value)
        if col.category is Category.INTEGER:
            number = round(number)
            if self.target is Target.DATABASE:
                lo, hi = int_limits(col)
                number = min(max(number, lo), hi)
            return number
        if col.category is Category.DECIMAL:
            scale = col.scale if col.scale is not None else 2
            number = Decimal(str(round(number, scale)))
            if col.precision is not None:
                limit = Decimal(10) ** (col.precision - scale) - Decimal(1).scaleb(-scale)
                number = min(max(number, -limit), limit)
            return number
        return round(float(number), int(plan.params.get("decimals", 2)))  # type: ignore[call-overload]

    def _odd_number(self, plan: ColumnPlan, value: Any) -> float:
        p = plan.params
        side = 1 if self.rng.random() < 0.5 else -1
        if plan.strategy in RANGED:
            lo, hi = float(p["min"]), float(p["max"])
            span = max(hi - lo, 1.0)
            far = span * self.rng.uniform(0.5, 3)
            return hi + far if side > 0 else lo - far
        if plan.strategy == "normal":
            mean, spread = float(p["mean"]), max(float(p["stddev"]), 1e-9)
            return mean + side * spread * self.rng.uniform(6, 10)
        current = float(value) if isinstance(value, int | float | Decimal) else 0.0
        if plan.strategy == "counter" or side < 0:
            return -(abs(current) + 1) * self.rng.uniform(1, 10)  # a meter that reads negative
        return (abs(current) + 1) * self.rng.uniform(100, 1000)

    def _orphan(self, col: ColumnInfo) -> Any:
        """A reference to a parent row that does not exist (files only)."""
        known = self.fk_values.get(col.name) or []
        numbers = [v for v in known if isinstance(v, int) and not isinstance(v, bool)]
        if col.category is Category.INTEGER or numbers:
            return (max(numbers) if numbers else 0) + self.rng.randint(1_000, 1_000_000)
        if col.category is Category.UUID:
            return uuid.UUID(int=self.rng.getrandbits(128), version=4)
        return f"missing-{self.rng.randint(1000, 9999)}"

    def _odd_time(self, col: ColumnInfo, value: Any, now: dt.datetime) -> Any:
        if self.target is Target.FILE and self.rng.random() < 0.3:
            # The "zero" date of many systems, still found in old exports.
            odd = dt.datetime(1970, 1, 1)
        else:
            # From the future: a clock that was set wrong. A few years at most, which every
            # engine accepts (MySQL's TIMESTAMP ends in 2038).
            odd = now + dt.timedelta(seconds=self.rng.randint(86_400, 3 * 365 * 86_400))
        if col.category is Category.DATE:
            return odd.date()
        if isinstance(value, dt.datetime) and value.tzinfo is not None:
            return odd.replace(tzinfo=value.tzinfo)
        return odd

    def _invalid(self, col: ColumnInfo, value: Any) -> Any:
        if col.category in TEXTUAL:
            return _fit(col, self._bad_text(value))
        # Files only: a value of the wrong type, as text.
        match col.category:
            case Category.INTEGER | Category.FLOAT | Category.DECIMAL:
                if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
                    options = [
                        f"{value}".replace(".", ","),  # decimal comma
                        f"{value} units",
                        f" {value} ",
                        "NaN",
                    ]
                else:
                    options = ["NaN"]
                return self.rng.choice([*options, *PLACEHOLDERS[:3]])
            case Category.DATE | Category.DATETIME:
                if isinstance(value, dt.date):
                    return self.rng.choice(
                        [
                            value.strftime("%d/%m/%Y"),
                            value.strftime("%m/%d/%Y %I:%M %p"),
                            value.strftime("%Y%m%d"),
                            f"{value.year}-02-30",
                            "0000-00-00",
                        ]
                    )
                return "0000-00-00"
            case Category.TIME:
                return self.rng.choice(["25:61:00", "noon", "7.30"])
            case Category.BOOLEAN:
                return self.rng.choice(["yes", "N", "1", "true ", "?"])
            case Category.UUID:
                text = str(value) if value is not None else str(uuid.uuid4())
                return self.rng.choice([text.replace("-", ""), text.upper(), text[:-4], "n/a"])
            case Category.ENUM:
                text = str(value) if value is not None else ""
                return self.rng.choice([text.upper(), f" {text}", *PLACEHOLDERS[:3]])
        return _SKIP

    def _bad_text(self, value: Any) -> str:
        text = "" if value is None else str(value)
        options = [f"  {text} ", self.rng.choice(PLACEHOLDERS)]
        if text and text.lower() != text.upper():
            options.append(text.swapcase())
        if "@" in text:
            options += [text.replace("@", ""), text.replace("@", " at ")]
        if re.search(r"\d", text):
            options.append(re.sub(r"\d", "O", text, count=1))  # letter O for a zero
        return self.rng.choice(options)


_SKIP = object()


def quality_report(injector: QualityInjector | None, table: str = "") -> list[str]:
    """Lines saying which problems were added and which were left out, for people."""
    if injector is None:
        return []
    prefix = f"{table}: " if table else ""
    lines = [f"{prefix}added {injector.summary()}."] if injector.summary() else []
    lines += [f"{prefix}{s}" for s in injector.skipped]
    if injector.file_would_take:
        lines.append(f"{prefix}{FILE_HINT}")
    return lines


def _fit(col: ColumnInfo, text: str) -> str:
    return text[: col.length] if col.length else text


_INT_BITS = (
    ("TINYINT", 8),
    ("SMALLINT", 16),
    ("MEDIUMINT", 24),
    ("BIGINT", 64),
)


def int_limits(col: ColumnInfo) -> tuple[int, int]:
    """Values an integer column holds on any engine that could have its type name."""
    name = col.type.upper()
    if col.precision and "NUMBER" in name:  # Oracle NUMBER(p)
        top = 10**col.precision - 1
        return -top, top
    bits = next((b for word, b in _INT_BITS if word in name), 32)
    if "UNSIGNED" in name:
        return 0, 2**bits - 1
    if bits == 8:
        return 0, 127  # MySQL's TINYINT is signed, SQL Server's goes from 0 to 255
    return -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
