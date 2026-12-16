"""Plan files: per-column settings for the CLI, kept in a TOML file next to your project.

``datafaker plan`` writes the suggested plan of some tables to a file. Edit it, then pass
it to ``fill``, ``stream``, ``export`` or ``sandbox`` with ``--plan``. Anything the file
does not mention keeps the suggestion, so a plan file can be as short as one column::

    locale = "es_CL"
    seed = 42
    timezone = "UTC"

    [tables.readings]
    rows = 5000
    stream_to = "kafka://localhost:9092/telemetry"  # optional, for `datafaker stream`

    [tables.readings.quality]   # dirty data on purpose, see datafaker.generate.quality
    duplicate_pct = 1

    [tables.readings.columns.temperature]
    strategy = "walk"
    min = 40
    max = 85
    null_pct = 2
"""

from __future__ import annotations

import datetime as dt
import json
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from datafaker.db.introspect import ColumnInfo, TableInfo
from datafaker.generate.generator import LOCALES, GenerationError, resolve_timezone
from datafaker.generate.heuristics import ColumnPlan, suggest
from datafaker.generate.quality import QualityError, QualitySettings, dump_quality, parse_quality
from datafaker.generate.sinks import SinkError, parse_target
from datafaker.generate.strategies import STRATEGIES, parse_params, strategies_for

TOP_KEYS = {"locale", "seed", "timezone", "tables"}
TABLE_KEYS = {"rows", "columns", "stream_to", "quality"}
COLUMN_KEYS = {"strategy", "null_pct"}


class PlanFileError(ValueError):
    """The plan file cannot be read or does not fit the database."""


@dataclass
class ColumnOverride:
    strategy: str | None = None
    params: dict[str, object] = field(default_factory=dict)
    null_pct: int | None = None


@dataclass
class TablePlan:
    rows: int | None = None
    # Kafka or MQTT URL that `stream` publishes to instead of inserting into the table.
    stream_to: str | None = None
    columns: dict[str, ColumnOverride] = field(default_factory=dict)
    quality: QualitySettings | None = None


@dataclass
class PlanFile:
    source: str = "plan file"
    locale: str | None = None
    seed: int | None = None
    timezone: str | None = None
    tables: dict[str, TablePlan] = field(default_factory=dict)

    def rows_for(self, table: str, default: int) -> int:
        plan = self.tables.get(table)
        return plan.rows if plan and plan.rows is not None else default

    def stream_to(self, table: str) -> str | None:
        plan = self.tables.get(table)
        return plan.stream_to if plan else None

    def plans_for(self, info: TableInfo) -> list[ColumnPlan]:
        """Suggested plan of every column, with this file's settings on top."""
        table = self.tables.get(info.name, TablePlan())
        known = {c.name for c in info.columns}
        unknown = sorted(set(table.columns) - known)
        if unknown:
            raise PlanFileError(
                f"{self.source}: table {info.name} has no column {', '.join(unknown)}."
            )
        return [
            _apply(col, table.columns.get(col.name), where=f"{self.source}: {info.name}.{col.name}")
            for col in info.columns
        ]

    def quality_for(
        self, info: TableInfo, overrides: dict[str, float | None] | None = None
    ) -> QualitySettings | None:
        """Data quality problems of this table, with table wide ``overrides`` on top."""
        table = self.tables.get(info.name)
        settings = table.quality if table else None
        if settings is not None:
            unknown = sorted(set(settings.columns) - {c.name for c in info.columns})
            if unknown:
                raise PlanFileError(
                    f"{self.source}: {info.name}.quality has no column {', '.join(unknown)}."
                )
        return with_overrides(settings, overrides)


def with_overrides(
    settings: QualitySettings | None, overrides: dict[str, float | None] | None
) -> QualitySettings | None:
    """``settings`` with the table wide rates that ``overrides`` sets (e.g. from --inject-*)."""
    if overrides and any(v is not None for v in overrides.values()):
        settings = (settings or QualitySettings()).with_table_rates(**overrides)
    return None if settings is None or settings.is_empty() else settings


def quality_or_overrides(
    plan: PlanFile | None, info: TableInfo, overrides: dict[str, float | None] | None = None
) -> QualitySettings | None:
    return plan.quality_for(info, overrides) if plan else with_overrides(None, overrides)


def plans_or_suggestions(plan: PlanFile | None, info: TableInfo) -> list[ColumnPlan]:
    return plan.plans_for(info) if plan else [suggest(c) for c in info.columns]


# -- reading -----------------------------------------------------------------------------


def load_plan(path: str | Path) -> PlanFile:
    file = Path(path).expanduser()
    try:
        content = file.read_bytes()
    except FileNotFoundError:
        raise PlanFileError(f"Plan file not found: {file}") from None
    except OSError as exc:
        raise PlanFileError(f"Could not read {file}: {exc}") from None
    return loads_plan(content, source=file.name)


def loads_plan(content: bytes, *, source: str = "plan file") -> PlanFile:
    """Read a plan from the bytes of a TOML file, e.g. an upload."""
    try:
        data = tomllib.loads(content.decode("utf-8"))
    except UnicodeDecodeError:
        raise PlanFileError(f"{source} is not a UTF-8 text file.") from None
    except tomllib.TOMLDecodeError as exc:
        raise PlanFileError(f"{source} is not valid TOML: {exc}") from None
    return parse_plan(data, source=source)


def parse_plan(data: dict[str, object], *, source: str = "plan file") -> PlanFile:
    _no_unknown_keys(data, TOP_KEYS, source)
    plan = PlanFile(source=source)

    locale = data.get("locale")
    if locale is not None:
        if locale not in LOCALES:
            raise PlanFileError(
                f"{source}: unknown locale {locale!r}. Use one of: {', '.join(sorted(LOCALES))}."
            )
        plan.locale = str(locale)

    seed = data.get("seed")
    if seed is not None:
        if not _is_int(seed):
            raise PlanFileError(f"{source}: seed must be a whole number.")
        plan.seed = int(seed)  # type: ignore[arg-type]

    timezone = data.get("timezone")
    if timezone is not None:
        if not isinstance(timezone, str):
            raise PlanFileError(f'{source}: timezone must be text, e.g. "UTC".')
        try:
            resolve_timezone(timezone)
        except GenerationError as exc:
            raise PlanFileError(f"{source}: {exc}") from None
        plan.timezone = timezone

    tables = data.get("tables", {})
    if not isinstance(tables, dict):
        raise PlanFileError(f"{source}: [tables] must be a table, e.g. [tables.readings].")
    for name, raw_table in tables.items():
        where = f"{source}: tables.{name}"
        if not isinstance(raw_table, dict):
            raise PlanFileError(f"{where} must be a table.")
        _no_unknown_keys(raw_table, TABLE_KEYS, where)
        table = TablePlan()
        rows = raw_table.get("rows")
        if rows is not None:
            if not _is_int(rows) or rows < 0:  # type: ignore[operator]
                raise PlanFileError(f"{where}: rows must be a whole number, 0 or more.")
            table.rows = int(rows)  # type: ignore[arg-type]
        stream_to = raw_table.get("stream_to")
        if stream_to is not None:
            if not isinstance(stream_to, str):
                raise PlanFileError(f'{where}: stream_to must be text, e.g. "mqtt://localhost/t".')
            try:
                parse_target(stream_to)
            except SinkError as exc:
                raise PlanFileError(f"{where}: stream_to: {exc}") from None
            table.stream_to = stream_to
        columns = raw_table.get("columns", {})
        if not isinstance(columns, dict):
            raise PlanFileError(f"{where}.columns must be a table.")
        for col_name, raw_col in columns.items():
            table.columns[col_name] = _parse_column(raw_col, f"{where}.columns.{col_name}")
        if "quality" in raw_table:
            try:
                table.quality = parse_quality(raw_table["quality"], f"{where}.quality")
            except QualityError as exc:
                raise PlanFileError(str(exc)) from None
        plan.tables[name] = table
    return plan


def _parse_column(raw: object, where: str) -> ColumnOverride:
    if not isinstance(raw, dict):
        raise PlanFileError(f"{where} must be a table.")
    strategy = raw.get("strategy")
    if strategy is not None and strategy not in STRATEGIES:
        raise PlanFileError(
            f"{where}: unknown strategy {strategy!r}. Use one of: {', '.join(STRATEGIES)}."
        )
    null_pct = raw.get("null_pct")
    if null_pct is not None and (not _is_int(null_pct) or not 0 <= null_pct <= 100):  # type: ignore[operator]
        raise PlanFileError(f"{where}: null_pct must be a whole number between 0 and 100.")
    params = {k: v for k, v in raw.items() if k not in COLUMN_KEYS}
    return ColumnOverride(
        strategy=strategy,  # type: ignore[arg-type]
        params=params,
        null_pct=None if null_pct is None else int(null_pct),  # type: ignore[arg-type]
    )


def _apply(col: ColumnInfo, override: ColumnOverride | None, *, where: str) -> ColumnPlan:
    base = suggest(col)
    if override is None:
        return base
    key = override.strategy or base.strategy
    allowed = {
        s.key
        for s in strategies_for(col.category, has_fk=bool(col.foreign_key), nullable=col.nullable)
    }
    allowed.add("db_default")
    if key not in allowed:
        raise PlanFileError(
            f"{where}: {key} does not fit the column type {col.type}. "
            f"Use one of: {', '.join(sorted(allowed))}."
        )
    accepted = {p.key for p in STRATEGIES[key].params}
    unknown = sorted(set(override.params) - accepted)
    if unknown:
        hint = f"it takes {', '.join(sorted(accepted))}" if accepted else "it takes no settings"
        raise PlanFileError(f"{where}: {key} has no setting {', '.join(unknown)}; {hint}.")
    raw = {k: _as_text(v, where, k) for k, v in override.params.items()}
    fallback = base.params if key == base.strategy else None
    try:
        params = parse_params(key, raw, fallback)
    except ValueError as exc:
        raise PlanFileError(f"{where}: {exc}") from None

    null_pct = base.null_pct if override.null_pct is None else override.null_pct
    if null_pct and not col.nullable:
        raise PlanFileError(f"{where}: the column is NOT NULL, so null_pct must be 0.")
    return ColumnPlan(col, key, params, null_pct)


def _as_text(value: object, where: str, key: str) -> str:
    """Plan values reach ``parse_params`` as text, the same path as the web form."""
    if isinstance(value, bool):
        raise PlanFileError(f"{where}: {key} cannot be true or false.")
    if isinstance(value, list):
        if not all(isinstance(v, str | int | float) and not isinstance(v, bool) for v in value):
            raise PlanFileError(f"{where}: {key} must be a list of plain values.")
        return ",".join(str(v) for v in value)
    if isinstance(value, str | int | float):
        return str(value)
    raise PlanFileError(f"{where}: {key} must be a number or text.")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _no_unknown_keys(data: dict[str, object], allowed: set[str], where: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise PlanFileError(
            f"{where}: unexpected {', '.join(unknown)}. Allowed here: {', '.join(sorted(allowed))}."
        )


# -- writing -----------------------------------------------------------------------------


def dump_plan(infos: Sequence[TableInfo], *, rows: int | None = None) -> str:
    """The suggested plan of these tables as an editable TOML document."""
    return dump_plans([(info, [suggest(c) for c in info.columns], rows) for info in infos])


def dump_plans(
    tables: Sequence[tuple[TableInfo, Sequence[ColumnPlan], int | None]],
    *,
    seed: int | None = None,
    locale: str | None = None,
    stream_to: dict[str, str] | None = None,
    quality: dict[str, QualitySettings] | None = None,
) -> str:
    """These plans as an editable TOML document: (table, column plans, rows or None).

    ``stream_to`` gives the Kafka or MQTT target of some tables, and ``quality`` the data
    quality problems of some tables, by table name.
    """
    quality = quality or {}
    lines = [
        "# datafaker plan file, written " + dt.datetime.now().strftime("%Y-%m-%d %H:%M") + ".",
        "# Edit what you want and delete what you don't: columns left out keep the suggestion.",
        "# Use it with --plan, e.g. datafaker fill <table> --plan <this file>,",
        "# or load it on the table's page in the web UI.",
        "# Strategies: " + ", ".join(STRATEGIES) + ".",
        "",
        f"locale = {_toml(locale)}"
        if locale
        else '# locale = "en_US"  # ' + ", ".join(sorted(LOCALES)),
        f"seed = {seed}" if seed is not None else "# seed = 42",
        '# timezone = "UTC"  # times are written in this zone: UTC, local or e.g. America/Santiago',
    ]
    for info, plans, rows in tables:
        lines += ["", f"[tables.{_key(info.name)}]"]
        lines.append(f"rows = {rows}" if rows is not None else "# rows = 100")
        target = (stream_to or {}).get(info.name)
        lines.append(
            f"stream_to = {_toml(target)}"
            if target
            else '# stream_to = "kafka://localhost:9092/telemetry"  # or mqtt://host/topic/{column}'
        )
        settings = quality.get(info.name)
        if settings is not None and not settings.is_empty():
            lines += dump_quality(_key(info.name), settings, _key)
        else:
            lines.append(
                f"# [tables.{_key(info.name)}.quality]  # dirty data on purpose, in percent: "
                "duplicate_pct, null_pct, out_of_range_pct, invalid_pct"
            )
        for plan in plans:
            col = plan.column
            notes = [col.type]
            if col.primary_key:
                notes.append("primary key")
            if col.foreign_key:
                notes.append(f"references {col.foreign_key}")
            if col.unique and not col.primary_key:
                notes.append("unique")
            if not col.nullable:
                notes.append("not null")
            lines += [
                "",
                f"[tables.{_key(info.name)}.columns.{_key(col.name)}]  # " + ", ".join(notes),
            ]
            lines.append(f"strategy = {_toml(plan.strategy)}")
            lines += [
                f"{_key(k)} = {_toml(v)}" if v is not None else f"# {_key(k)} =   (not set)"
                for k, v in plan.params.items()
            ]
            if col.nullable and plan.strategy not in {"db_default", "null"}:
                lines.append(f"null_pct = {plan.null_pct}")
    return "\n".join(lines) + "\n"


def _key(name: str) -> str:
    bare = name.replace("_", "").replace("-", "").isalnum() and name.isascii()
    return name if bare else _toml(name)


def _toml(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)
