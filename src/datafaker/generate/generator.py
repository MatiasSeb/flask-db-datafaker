"""Turn column plans into rows of values."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import random
import uuid
from collections.abc import Iterator, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from faker import Faker

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.heuristics import ColumnPlan
from datafaker.generate.quality import QualityError, QualityInjector, QualitySettings, Target
from datafaker.generate.relations import ParentPicker, ParentsFullError
from datafaker.generate.strategies import FAKER_PROVIDERS, number_map, weighted_values

LOCALES: dict[str, str] = {
    "en_US": "English (US)",
    "es_CL": "Español (Chile)",
    "es_ES": "Español (España)",
    "es_MX": "Español (México)",
    "pt_BR": "Português (Brasil)",
    "fr_FR": "Français",
    "de_DE": "Deutsch",
    "it_IT": "Italiano",
    "ja_JP": "日本語",
}

UNIQUE_RETRIES = 200
DEFAULT_TIMEZONE = "UTC"
# Strategies whose next value depends on the previous one; they may keep one per group.
STATEFUL = frozenset({"walk", "counter", "state"})
# Hours of a "cycle" are counted from a Monday at midnight, so a 168 hour period is a week.
CYCLE_EPOCH = dt.datetime(2000, 1, 3)


class GenerationError(ValueError):
    """Raised when the plan cannot produce valid rows (e.g. FK target table is empty)."""


def default_timezone() -> str:
    """``DATAFAKER_TIMEZONE`` when set, else UTC."""
    return os.environ.get("DATAFAKER_TIMEZONE", "").strip() or DEFAULT_TIMEZONE


def resolve_timezone(name: str | None) -> dt.tzinfo | None:
    """``UTC``, ``local`` (this computer's zone, returned as None) or an IANA name."""
    name = (name or default_timezone()).strip()
    if name.lower() == "local":
        return None
    if name.upper() == "UTC":
        return dt.UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise GenerationError(
            f"Unknown time zone {name!r}. Use UTC, local or a name such as America/Santiago."
        ) from None


def now_in(tz: dt.tzinfo | None) -> dt.datetime:
    """Current time in ``tz`` (None: local) as a naive datetime, to the second."""
    now = dt.datetime.now(tz) if tz is not None else dt.datetime.now()
    return now.replace(tzinfo=None, microsecond=0)


class RowGenerator:
    """Produces rows for a table from a list of column plans.

    State such as sequences, random walks and already used unique values lives on the
    instance, so successive calls to ``rows`` continue where the previous one stopped.
    """

    def __init__(
        self,
        plans: Sequence[ColumnPlan],
        *,
        seed: int | None = None,
        locale: str = "en_US",
        fk_values: dict[str, list[Any]] | None = None,
        existing_unique: dict[str, set[Any]] | None = None,
        now: dt.datetime | None = None,
        timezone: str | None = None,
        fk_counts: dict[str, dict[Any, int]] | None = None,
        unique_keys: dict[tuple[str, ...], set[tuple[Any, ...]]] | None = None,
        quality: QualitySettings | None = None,
        target: Target = Target.DATABASE,
        checked: frozenset[str] = frozenset(),
        keep_fresh: frozenset[str] = frozenset(),
    ) -> None:
        """``fk_counts``: rows each parent already has, per foreign key column.

        ``unique_keys``: composite unique keys (tuples of column names) with the combinations
        already used; no generated row repeats one.
        """
        if locale not in LOCALES:
            raise GenerationError(f"Unsupported locale: {locale}")
        self.plans = [p for p in plans if p.strategy != "db_default"]
        self.rng = random.Random(seed)  # noqa: S311 - fake data, not security
        self.seed = seed
        self.faker = Faker(locale)
        self.faker.seed_instance(seed if seed is not None else self.rng.randrange(2**32))
        self.fk_values = fk_values or {}
        self.fk_counts = fk_counts or {}
        self._pickers: dict[str, ParentPicker] = {}
        self.seen: dict[str, set[Any]] = {
            p.column.name: set((existing_unique or {}).get(p.column.name, set()))
            for p in self.plans
            if p.column.unique
        }
        by_name = {p.column.name: p for p in self.plans}
        self.unique_keys: dict[tuple[str, ...], set[tuple[Any, ...]]] = {
            key: set(used)
            for key, used in (unique_keys or {}).items()
            if all(name in by_name for name in key)
        }
        self.tz = resolve_timezone(timezone)
        self.now = now or self.current_time()
        # Stream mode: time series continue after ``last_time`` instead of ending at ``now``
        # with a fixed interval, so successive ticks never overlap.
        self.continuous = False
        self.last_time: dict[str, dt.datetime] = {}
        self._run_base: dict[str, dt.datetime] = {}
        self._group_seed: int | None = None
        self._state: dict[Any, Any] = {}
        self._hold: dict[Any, int] = {}  # rows left before a "state" column changes
        self._produced = 0
        self._run_start = 0
        for p in self.plans:
            missing_fk = p.strategy == "foreign_key" and not self.fk_values.get(p.column.name)
            if missing_fk and not p.column.nullable:
                raise GenerationError(
                    f"Column {p.column.name} references {p.column.foreign_key}, "
                    "which has no rows yet. Fill that table first."
                )
        # Data quality problems on top of the plan, from their own random generator.
        self.quality: QualityInjector | None = None
        if quality is not None and not quality.is_empty():
            try:
                self.quality = QualityInjector(
                    quality,
                    self.plans,
                    target=target,
                    seed=seed,
                    checked=checked,
                    keep_fresh=keep_fresh,
                    fk_values=self.fk_values,
                )
            except QualityError as exc:
                raise GenerationError(str(exc)) from None
        generated = set(self.columns)
        for p in self.plans:
            group = self.group_column(p)
            if group and group not in generated:
                raise GenerationError(
                    f"Column {p.column.name} keeps a signal per {group}, but {group} is not "
                    "generated here (it is left to the database or is not a column of this "
                    "table)."
                )
            source = self.source_column(p)
            if source and source not in generated:
                raise GenerationError(
                    f"Column {p.column.name} follows {source}, but {source} is not generated "
                    "here (it is left to the database or is not a column of this table)."
                )
            if source == p.column.name:
                raise GenerationError(f"Column {p.column.name} cannot follow itself.")
        self._maps = {
            p.column.name: number_map(p.params.get("map") or "")
            for p in self.plans
            if p.strategy == "correlated"
        }
        self._ordered = self._generation_order()

    @property
    def columns(self) -> list[str]:
        return [p.column.name for p in self.plans]

    def current_time(self) -> dt.datetime:
        return now_in(self.tz)

    @staticmethod
    def group_column(plan: ColumnPlan) -> str:
        """The column whose values each get their own signal, meter or state, or ''."""
        if plan.strategy not in STATEFUL:
            return ""
        return str(plan.params.get("group_by") or "").strip()

    @staticmethod
    def walk_key(name: str, group: Any) -> Any:
        """Key of a column's state: the column, or (column, group value) with ``group_by``."""
        return (name, group) if group is not None else name

    @staticmethod
    def source_column(plan: ColumnPlan) -> str:
        """The column a ``correlated`` column follows, or ''."""
        if plan.strategy != "correlated":
            return ""
        return str(plan.params.get("source") or "").strip()

    def _order(self, plan: ColumnPlan) -> int:
        # Columns kept per group read their group's value and cycles read the row's time,
        # so both come after the others.
        if plan.strategy == "cycle":
            return 2
        return 1 if self.group_column(plan) else 0

    def _generation_order(self) -> list[ColumnPlan]:
        """Plans in the order their values are drawn: each after the columns it reads.

        Plans that read no other column keep the order they always had, so the same seed
        gives the same values as before.
        """
        by_name = {p.column.name: p for p in self.plans}
        ordered: list[ColumnPlan] = []
        done: set[str] = set()
        visiting: list[str] = []

        def visit(plan: ColumnPlan) -> None:
            name = plan.column.name
            if name in done:
                return
            if name in visiting:
                loop = [*visiting[visiting.index(name) :], name]
                raise GenerationError(
                    "These columns follow each other in a loop: " + " -> ".join(loop) + ". "
                    "Make one of them follow nothing."
                )
            visiting.append(name)
            for dep in (self.source_column(plan), self.group_column(plan)):
                if dep and dep in by_name:
                    visit(by_name[dep])
            visiting.pop()
            done.add(name)
            ordered.append(plan)

        for plan in sorted(self.plans, key=self._order):
            visit(plan)
        return ordered

    def rows(self, count: int, *, total: int | None = None) -> list[dict[str, Any]]:
        """Generate ``count`` rows. ``total`` is the full run size, used by time series."""
        if total is None:
            total = count
            self._run_start = self._produced
        rows = [self._row(total) for _ in range(count)]
        if self.quality is not None and self.quality.active:
            self.quality.apply(rows, now=self.now)
        return rows

    def iter_batches(self, count: int, batch_size: int) -> Iterator[list[dict[str, Any]]]:
        self._run_start = self._produced  # time series positions restart for each run
        remaining = count
        while remaining > 0:
            n = min(batch_size, remaining)
            yield self.rows(n, total=count)
            remaining -= n

    # -- internals -------------------------------------------------------------------

    def _row(self, total: int) -> dict[str, Any]:
        index = self._produced
        self._produced += 1
        row: dict[str, Any] = {}
        for plan in self._ordered:
            col = plan.column
            if col.nullable and plan.null_pct and self.rng.randrange(100) < plan.null_pct:
                row[col.name] = None
                continue
            row[col.name] = self._column_value(plan, index, total, row)
        for key in self.unique_keys:
            self._unique_combination(key, index, total, row)
        return {name: row[name] for name in self.columns}

    def _column_value(self, plan: ColumnPlan, index: int, total: int, row: dict[str, Any]) -> Any:
        col = plan.column
        if col.unique:
            value = self._unique_value(plan, index, total, row)
        else:
            value = coerce(self._value(plan, index, total, row), col)
        if col.timezone and isinstance(value, dt.datetime) and value.tzinfo is None:
            # Times are wall clock times of the chosen zone: say which, so a column
            # that stores the zone (timestamptz) keeps the right instant.
            zone = self.tz or dt.datetime.now().astimezone().tzinfo
            value = value.replace(tzinfo=zone)
        return value

    def _unique_combination(
        self, key: tuple[str, ...], index: int, total: int, row: dict[str, Any]
    ) -> None:
        """Draw columns of ``key`` again until their combination is new.

        A combination with a NULL never collides: databases let NULLs repeat in unique keys.
        """
        used = self.unique_keys[key]
        plans = [p for p in self.plans if p.column.name in key]
        for _ in range(UNIQUE_RETRIES):
            combination = tuple(row[name] for name in key)
            if any(v is None for v in combination) or combination not in used:
                used.add(combination)
                return
            plan = self.rng.choice(plans)
            row[plan.column.name] = self._column_value(plan, index, total, row)
        raise GenerationError(
            f"Could not find a new combination of {', '.join(key)}, which must be unique "
            "together. Widen the range of one of them or generate fewer rows."
        )

    def _unique_value(self, plan: ColumnPlan, index: int, total: int, row: dict[str, Any]) -> Any:
        col = plan.column
        seen = self.seen[col.name]
        value: Any = None
        for _ in range(UNIQUE_RETRIES):
            value = coerce(self._value(plan, index, total, row), col)
            if value is None or value not in seen:
                break
        else:
            value = self._force_unique(value, col, seen)
        if value is not None:
            seen.add(value)
        return value

    def _force_unique(self, value: Any, col: ColumnInfo, seen: set[Any]) -> Any:
        if col.category is Category.INTEGER:
            numbers = [v for v in seen if isinstance(v, int)]
            return (max(numbers) if numbers else 0) + 1
        if col.category in {Category.STRING, Category.TEXT}:
            base = str(value)
            n = 1
            while True:
                suffix = f"-{n}"
                limit = col.length or len(base) + len(suffix)
                candidate = base[: max(limit - len(suffix), 0)] + suffix
                if candidate not in seen:
                    return candidate
                n += 1
        raise GenerationError(
            f"Could not find a new unique value for {col.name}. "
            "Widen its range or generate fewer rows."
        )

    def _value(self, plan: ColumnPlan, index: int, total: int, row: dict[str, Any]) -> Any:
        p = plan.params
        name = plan.column.name
        match plan.strategy:
            case "null":
                return None
            case "faker":
                provider = str(p["provider"])
                if provider not in FAKER_PROVIDERS:
                    raise GenerationError(f"Unknown Faker provider: {provider}")
                return getattr(self.faker, provider)()
            case "pattern":
                return self.faker.bothify(str(p["pattern"]), letters="ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            case "int_range":
                return self.rng.randint(int(p["min"]), int(p["max"]))
            case "float_range":
                return round(self.rng.uniform(float(p["min"]), float(p["max"])), int(p["decimals"]))
            case "walk":
                lo, hi, step = float(p["min"]), float(p["max"]), float(p["step"])
                key, rng = self._keyed(plan, row)
                current = self._state.get(key)
                if current is None:
                    # Each group starts from its own point, drawn from its own seed.
                    current = rng.uniform(lo + (hi - lo) * 0.3, lo + (hi - lo) * 0.7)
                else:
                    current += self.rng.uniform(-step, step)
                    if current > hi:  # bounce off the limits
                        current = hi - (current - hi)
                    if current < lo:
                        current = lo + (lo - current)
                    current = min(max(current, lo), hi)
                self._state[key] = current
                if self._spike(p):  # a short excursion above max; the signal goes on as before
                    return round(hi + (hi - lo) * self.rng.uniform(0.1, 0.5), int(p["decimals"]))
                return round(current, int(p["decimals"]))
            case "counter":
                key, rng = self._keyed(plan, row)
                current = self._state.get(key)
                low, high = float(p["min_increase"]), float(p["max_increase"])
                if current is None:
                    current = float(p["start"])
                    if key != name:  # meters of different groups do not all read the same
                        current += rng.uniform(0, max(high, 1.0) * 1000)
                else:
                    current += self.rng.uniform(low, high)
                self._state[key] = current
                return round(current, int(p["decimals"]))
            case "cycle":
                return self._cycle(p, row)
            case "normal":
                mean, spread = float(p["mean"]), float(p["stddev"])
                value = self.rng.gauss(mean, spread)
                if self._spike(p):  # out of spec: beyond three standard deviations
                    side = 1 if self.rng.random() < 0.5 else -1
                    value = mean + side * spread * self.rng.uniform(3.5, 6)
                return round(value, int(p["decimals"]))
            case "state":
                return self._machine_state(plan, row)
            case "correlated":
                return self._correlated(plan, row)
            case "sequence":
                key = f"{name}:seq"
                value = self._state.get(key, int(p["start"]))
                self._state[key] = value + int(p["step"])
                return value
            case "choice":
                options = weighted_values(p["values"])
                values = [v for v, _ in options]
                if len({w for _, w in options}) == 1:  # no weights: same draws as before
                    return self.rng.choice(values)
                return self.rng.choices(values, weights=[w for _, w in options])[0]
            case "boolean":
                return self.rng.randrange(100) < int(p["true_pct"])
            case "recent":
                seconds = int(p["days"]) * 86400
                return self.now - dt.timedelta(seconds=self.rng.randint(0, max(seconds, 0)))
            case "timeseries":
                interval = int(p["interval"])
                position = index - self._run_start
                if self.continuous:
                    return self._continued_time(name, interval, position, total)
                return self.now - dt.timedelta(seconds=interval * (total - 1 - position))
            case "time":
                return self.faker.time_object()
            case "uuid":
                return uuid.UUID(int=self.rng.getrandbits(128), version=4)
            case "foreign_key":
                return self._parent(plan)
            case "json":
                return {
                    "id": index + 1,
                    "label": self.faker.word(),
                    "value": self.rng.randint(0, 100),
                }
            case "bytes":
                return self.rng.randbytes(int(p["size"]))
        raise GenerationError(f"Unknown strategy: {plan.strategy}")

    def _parent(self, plan: ColumnPlan) -> Any:
        """A key of the referenced table, spread over parents as the plan says."""
        name = plan.column.name
        picker = self._pickers.get(name)
        if picker is None:
            values = self.fk_values.get(name)
            if not values:
                return None
            unique = plan.column.unique
            counts = dict(self.fk_counts.get(name, {}))
            if unique:  # one row per parent: keys already used count as full
                counts.update({v: max(counts.get(v, 0), 1) for v in self.seen.get(name, ())})
            picker = ParentPicker(
                values,
                plan.params,
                draw=self.rng,
                setup=self._group_rng(name, "parents"),
                cap=1 if unique and not _plain_parents(plan.params) else 0,
                counts=counts,
            )
            self._pickers[name] = picker
        try:
            return picker.pick()
        except ParentsFullError as exc:
            raise GenerationError(
                f"Column {name}: {exc}. Generate fewer rows, raise max_per_parent or "
                "add rows to the referenced table."
            ) from None

    def _keyed(self, plan: ColumnPlan, row: dict[str, Any]) -> tuple[Any, random.Random]:
        """State key of a stateful column, and the generator to draw its starting point."""
        name, group = plan.column.name, self.group_column(plan)
        if not group:
            return name, self.rng
        return self.walk_key(name, row.get(group)), self._group_rng(name, row.get(group))

    def _spike(self, p: dict[str, object]) -> bool:
        pct = float(p.get("spike_pct") or 0)  # type: ignore[arg-type]
        # Draw only when spikes are on, so plans without them keep their exact values.
        return pct > 0 and self.rng.uniform(0, 100) < pct

    def _cycle(self, p: dict[str, object], row: dict[str, Any]) -> float:
        """A value that follows the time of day (or any period) of the row's time column."""
        lo, hi = float(p["min"]), float(p["max"])  # type: ignore[arg-type]
        series = [row.get(q.column.name) for q in self.plans if q.strategy == "timeseries"]
        times = [v for v in [*series, *row.values()] if isinstance(v, dt.date)]
        moment = times[0] if times else None
        if moment is None:
            moment = self.now
        elif not isinstance(moment, dt.datetime):
            moment = dt.datetime.combine(moment, dt.time(12))
        hours = (moment.replace(tzinfo=None) - CYCLE_EPOCH).total_seconds() / 3600
        period = float(p["period_hours"])  # type: ignore[arg-type]
        angle = 2 * math.pi * (hours - float(p["peak_hour"])) / period  # type: ignore[arg-type]
        if p.get("shape") == "daylight":
            level = max(math.cos(angle), 0.0)  # positive for half the period around the peak
        else:
            level = (math.cos(angle) + 1) / 2
        value = lo + (hi - lo) * level
        noise = float(p["noise"])  # type: ignore[arg-type]
        if noise and level > 0:
            value += self.rng.uniform(-noise, noise)
        return round(min(max(value, lo), hi), int(p["decimals"]))  # type: ignore[arg-type]

    def _correlated(self, plan: ColumnPlan, row: dict[str, Any]) -> float | None:
        """``offset + factor * source ** exponent``, plus noise, kept between min and max.

        A text source (a machine state, a shift) is turned into a number with ``map``. A NULL
        source gives NULL, or just the offset when this column cannot be NULL.
        """
        p = plan.params
        name, source = plan.column.name, self.source_column(plan)
        base = self._as_number(row.get(source), self._maps[name], name, source)
        if base is None:
            if plan.column.nullable:
                return None
            base = 0.0
        exponent = float(p.get("exponent", 1.0))  # type: ignore[arg-type]
        if exponent != 1.0:
            base = math.copysign(abs(base) ** exponent, base)
        value = float(p["offset"]) + float(p["factor"]) * base  # type: ignore[arg-type]
        noise = float(p.get("noise") or 0)  # type: ignore[arg-type]
        if noise:
            value += self.rng.uniform(-noise, noise)
        if p.get("min") is not None:
            value = max(value, float(p["min"]))  # type: ignore[arg-type]
        if p.get("max") is not None:
            value = min(value, float(p["max"]))  # type: ignore[arg-type]
        return round(value, int(p["decimals"]))  # type: ignore[call-overload]

    @staticmethod
    def _as_number(value: Any, mapping: dict[str, float], name: str, source: str) -> float | None:
        if value is None:
            return None
        if mapping:
            key = str(value).lower() if isinstance(value, bool) else str(value)
            if key in mapping:
                return mapping[key]
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        if isinstance(value, int | float | Decimal):
            return float(value)
        try:
            return float(str(value))
        except ValueError:
            raise GenerationError(
                f"Column {name} follows {source}, whose value {value!r} is not a number. "
                f"Give {name} a number for each value of {source}, e.g. map = "
                f'"{value}:10,...".'
            ) from None

    def _machine_state(self, plan: ColumnPlan, row: dict[str, Any]) -> str:
        """Keep a state for a random number of rows (``avg_rows`` on average), then switch."""
        options = weighted_values(plan.params["values"])
        key, rng = self._keyed(plan, row)
        current = self._state.get(key)
        average = int(plan.params["avg_rows"])  # type: ignore[call-overload]
        left = self._hold.get(key)
        if current is not None and left is None:  # resumed from the table: keep it a while
            left = self.rng.randint(1, max(2 * average - 1, 1))
        if current is None or not left:
            if current is None:
                # The first state of each group is drawn from its own seed.
                pool = options
            else:
                pool = [(v, w) for v, w in options if v != str(current)] or options
                rng = self.rng
            current = rng.choices([v for v, _ in pool], weights=[w for _, w in pool])[0]
            left = rng.randint(1, max(2 * average - 1, 1))
        self._state[key] = current
        self._hold[key] = left - 1  # type: ignore[operator]
        return str(current)

    def _group_rng(self, name: str, group: Any) -> random.Random:
        if self._group_seed is None:
            self._group_seed = self.seed if self.seed is not None else self.rng.getrandbits(64)
        return random.Random(f"{self._group_seed}|{name}|{group!r}")  # noqa: S311

    def _continued_time(self, name: str, interval: int, position: int, total: int) -> dt.datetime:
        """Spread this run's rows after the last time written, up to ``now``.

        Times only move forward: from one run to the next and within a run. Without a last
        time (empty table) the run ends at ``now`` with ``interval`` seconds between rows.
        """
        if position == 0 or name not in self._run_base:
            last = self.last_time.get(name)
            if last is None:
                last = self.now - dt.timedelta(seconds=interval * total)
            self._run_base[name] = last
        base = self._run_base[name]
        span = (self.now - base).total_seconds()
        if span <= 0:  # the last time is ahead of the clock: keep going forward anyway
            value = base + dt.timedelta(seconds=interval * (position + 1))
        elif span >= total:  # at least a second per row: keep whole seconds
            value = base + dt.timedelta(seconds=int(span * (position + 1) // total))
        else:
            value = base + dt.timedelta(microseconds=int(span * 1e6 * (position + 1) // total))
        self.last_time[name] = value
        return value


def _plain_parents(params: dict[str, object]) -> bool:
    """True when a foreign key uses no setting of its own (draws as in earlier versions)."""
    return (
        str(params.get("distribution") or "uniform") == "uniform"
        and float(params.get("parents_pct") or 100) >= 100  # type: ignore[arg-type]
        and not params.get("min_per_parent")
        and not params.get("max_per_parent")
    )


def coerce(value: Any, col: ColumnInfo) -> Any:
    """Convert a generated value to what the column type expects."""
    if value is None:
        return None
    cat = col.category
    if cat is Category.STRING:
        text = str(value)
        return text[: col.length] if col.length else text
    if cat is Category.TEXT:
        return json.dumps(value) if isinstance(value, dict) else str(value)
    if cat is Category.INTEGER:
        return round(value) if isinstance(value, float) else int(value)
    if cat is Category.FLOAT:
        return float(value)
    if cat is Category.DECIMAL:
        scale = col.scale if col.scale is not None else 2
        quant = Decimal(1).scaleb(-scale)
        number = Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)
        if col.precision is not None:  # spikes and wide spreads must still fit NUMERIC(p, s)
            limit = Decimal(10) ** (col.precision - scale) - quant
            number = min(max(number, -limit), limit)
        return number
    if cat is Category.BOOLEAN:
        return bool(value)
    if cat is Category.DATE:
        return value.date() if isinstance(value, dt.datetime) else value
    if cat is Category.DATETIME:
        if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
            return dt.datetime.combine(value, dt.time())
        return value
    if cat is Category.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    return value
