"""Turn column plans into rows of values."""

from __future__ import annotations

import datetime as dt
import json
import random
import uuid
from collections.abc import Iterator, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from faker import Faker

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.heuristics import ColumnPlan
from datafaker.generate.strategies import FAKER_PROVIDERS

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


class GenerationError(ValueError):
    """Raised when the plan cannot produce valid rows (e.g. FK target table is empty)."""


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
    ) -> None:
        if locale not in LOCALES:
            raise GenerationError(f"Unsupported locale: {locale}")
        self.plans = [p for p in plans if p.strategy != "db_default"]
        self.rng = random.Random(seed)  # noqa: S311 - fake data, not security
        self.faker = Faker(locale)
        self.faker.seed_instance(seed if seed is not None else self.rng.randrange(2**32))
        self.fk_values = fk_values or {}
        self.seen: dict[str, set[Any]] = {
            p.column.name: set((existing_unique or {}).get(p.column.name, set()))
            for p in self.plans
            if p.column.unique
        }
        self.now = now or dt.datetime.now().replace(microsecond=0)
        self._state: dict[str, Any] = {}
        self._produced = 0
        self._run_start = 0
        for p in self.plans:
            missing_fk = p.strategy == "foreign_key" and not self.fk_values.get(p.column.name)
            if missing_fk and not p.column.nullable:
                raise GenerationError(
                    f"Column {p.column.name} references {p.column.foreign_key}, "
                    "which has no rows yet. Fill that table first."
                )

    @property
    def columns(self) -> list[str]:
        return [p.column.name for p in self.plans]

    def rows(self, count: int, *, total: int | None = None) -> list[dict[str, Any]]:
        """Generate ``count`` rows. ``total`` is the full run size, used by time series."""
        if total is None:
            total = count
            self._run_start = self._produced
        return [self._row(total) for _ in range(count)]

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
        for plan in self.plans:
            col = plan.column
            if col.nullable and plan.null_pct and self.rng.randrange(100) < plan.null_pct:
                row[col.name] = None
                continue
            if col.unique:
                row[col.name] = self._unique_value(plan, index, total)
            else:
                row[col.name] = coerce(self._value(plan, index, total), col)
        return row

    def _unique_value(self, plan: ColumnPlan, index: int, total: int) -> Any:
        col = plan.column
        seen = self.seen[col.name]
        value: Any = None
        for _ in range(UNIQUE_RETRIES):
            value = coerce(self._value(plan, index, total), col)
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

    def _value(self, plan: ColumnPlan, index: int, total: int) -> Any:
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
                current = self._state.get(name)
                if current is None:
                    current = self.rng.uniform(lo + (hi - lo) * 0.3, lo + (hi - lo) * 0.7)
                else:
                    current += self.rng.uniform(-step, step)
                    if current > hi:  # bounce off the limits
                        current = hi - (current - hi)
                    if current < lo:
                        current = lo + (lo - current)
                    current = min(max(current, lo), hi)
                self._state[name] = current
                return round(current, int(p["decimals"]))
            case "sequence":
                key = f"{name}:seq"
                value = self._state.get(key, int(p["start"]))
                self._state[key] = value + int(p["step"])
                return value
            case "choice":
                values = [v.strip() for v in str(p["values"]).split(",") if v.strip()]
                return self.rng.choice(values)
            case "boolean":
                return self.rng.randrange(100) < int(p["true_pct"])
            case "recent":
                seconds = int(p["days"]) * 86400
                return self.now - dt.timedelta(seconds=self.rng.randint(0, max(seconds, 0)))
            case "timeseries":
                interval = int(p["interval"])
                position = index - self._run_start
                return self.now - dt.timedelta(seconds=interval * (total - 1 - position))
            case "time":
                return self.faker.time_object()
            case "uuid":
                return uuid.UUID(int=self.rng.getrandbits(128), version=4)
            case "foreign_key":
                values = self.fk_values.get(name)
                return self.rng.choice(values) if values else None
            case "json":
                return {
                    "id": index + 1,
                    "label": self.faker.word(),
                    "value": self.rng.randint(0, 100),
                }
            case "bytes":
                return self.rng.randbytes(int(p["size"]))
        raise GenerationError(f"Unknown strategy: {plan.strategy}")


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
        return int(value)
    if cat is Category.FLOAT:
        return float(value)
    if cat is Category.DECIMAL:
        scale = col.scale if col.scale is not None else 2
        quant = Decimal(1).scaleb(-scale)
        return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)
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
