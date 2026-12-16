"""Ways to produce a value for a column, and the parameters each one takes."""

from __future__ import annotations

from dataclasses import dataclass, field

from datafaker.db.introspect import Category

# Faker providers that may be chosen from the UI. Kept to an allowlist on purpose: the
# provider name comes from a form field and is resolved with getattr on a Faker instance.
FAKER_PROVIDERS: dict[str, str] = {
    "name": "Full name",
    "first_name": "First name",
    "last_name": "Last name",
    "user_name": "Username",
    "email": "Email",
    "phone_number": "Phone number",
    "address": "Address",
    "street_address": "Street address",
    "city": "City",
    "state": "State / region",
    "country": "Country",
    "country_code": "Country code",
    "postcode": "Postal code",
    "company": "Company",
    "job": "Job title",
    "catch_phrase": "Catch phrase",
    "url": "URL",
    "domain_name": "Domain",
    "ipv4": "IPv4",
    "ipv6": "IPv6",
    "mac_address": "MAC address",
    "user_agent": "User agent",
    "word": "Word",
    "sentence": "Sentence",
    "paragraph": "Paragraph",
    "text": "Text",
    "slug": "Slug",
    "color_name": "Color name",
    "hex_color": "Hex color",
    "currency_code": "Currency code",
    "iban": "IBAN",
    "license_plate": "License plate",
    "file_name": "File name",
    "sha256": "SHA-256 hash",
    "date_of_birth": "Date of birth",
    "latitude": "Latitude",
    "longitude": "Longitude",
}


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    kind: str  # "int", "float", "text", "choice", "column" (another column of the table)
    default: object = None
    choices: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Strategy:
    key: str
    label: str
    categories: frozenset[Category] | None  # None means any category
    params: tuple[Param, ...] = field(default_factory=tuple)


# How the rows of a child table are spread over the rows of its parent table.
FK_DISTRIBUTIONS: tuple[tuple[str, str], ...] = (
    ("uniform", "Even (every parent alike)"),
    ("zipf", "Skewed (Zipf: a few parents get most rows)"),
    ("pareto", "80/20 (Pareto)"),
)

# Shapes of the "cycle" strategy.
CYCLE_SHAPES: tuple[tuple[str, str], ...] = (
    ("sine", "Smooth wave (min at the opposite hour)"),
    ("daylight", "Daylight (min at night, peak at midday)"),
)

ALL = None
NUMERIC = frozenset({Category.INTEGER, Category.FLOAT, Category.DECIMAL})
TEXTUAL = frozenset({Category.STRING, Category.TEXT})
TEMPORAL = frozenset({Category.DATETIME, Category.DATE})

STRATEGIES: dict[str, Strategy] = {
    s.key: s
    for s in [
        Strategy("db_default", "Leave to the database", ALL),
        Strategy("null", "Always NULL", ALL),
        Strategy(
            "faker",
            "Faker",
            frozenset(TEXTUAL | {Category.DATE, Category.DATETIME, Category.DECIMAL}),
            (
                Param(
                    "provider",
                    "Provider",
                    "choice",
                    "word",
                    tuple(FAKER_PROVIDERS.items()),
                ),
            ),
        ),
        Strategy(
            "pattern",
            "Pattern (# digit, ? letter)",
            TEXTUAL,
            (Param("pattern", "Pattern", "text", "??-#####"),),
        ),
        Strategy(
            "int_range",
            "Random integer",
            NUMERIC,
            (Param("min", "Min", "int", 0), Param("max", "Max", "int", 1000)),
        ),
        Strategy(
            "float_range",
            "Random decimal",
            NUMERIC,
            (
                Param("min", "Min", "float", 0.0),
                Param("max", "Max", "float", 1000.0),
                Param("decimals", "Decimals", "int", 2),
            ),
        ),
        Strategy(
            "walk",
            "Sensor signal (random walk)",
            NUMERIC,
            (
                Param("min", "Min", "float", 0.0),
                Param("max", "Max", "float", 100.0),
                Param("step", "Max change per row", "float", 1.0),
                Param("decimals", "Decimals", "int", 2),
                Param("group_by", "Separate signal per (column)", "column", ""),
                Param("spike_pct", "% rows with a spike above max", "float", 0.0),
            ),
        ),
        Strategy(
            "counter",
            "Meter that only goes up (counter)",
            NUMERIC,
            (
                Param("start", "Start", "float", 0.0),
                Param("min_increase", "Min increase per row", "float", 0.0),
                Param("max_increase", "Max increase per row", "float", 1.0),
                Param("decimals", "Decimals", "int", 2),
                Param("group_by", "Separate meter per (column)", "column", ""),
            ),
        ),
        Strategy(
            "cycle",
            "Daily cycle (follows the time column)",
            NUMERIC,
            (
                Param("min", "Min", "float", 0.0),
                Param("max", "Max", "float", 100.0),
                Param("shape", "Shape", "choice", "sine", CYCLE_SHAPES),
                Param("peak_hour", "Peak at hour", "float", 14.0),
                Param("period_hours", "Period (hours)", "float", 24.0),
                Param("noise", "Noise (+/-)", "float", 0.0),
                Param("decimals", "Decimals", "int", 2),
            ),
        ),
        Strategy(
            "normal",
            "Measurement around a target (normal)",
            NUMERIC,
            (
                Param("mean", "Target (mean)", "float", 50.0),
                Param("stddev", "Spread (std dev)", "float", 5.0),
                Param("decimals", "Decimals", "int", 2),
                Param("spike_pct", "% rows out of spec", "float", 0.0),
            ),
        ),
        Strategy(
            "correlated",
            "Follows another column (correlated)",
            NUMERIC,
            (
                Param("source", "Follows (column)", "column", ""),
                Param("factor", "Change per unit of source", "float", 1.0),
                Param("offset", "Plus (offset)", "float", 0.0),
                Param("exponent", "Source to the power of", "float", 1.0),
                Param("map", "Number per source value (value:number,...)", "text", ""),
                Param("noise", "Noise (+/-)", "float", 0.0),
                Param("min", "Min (blank: none)", "float", None),
                Param("max", "Max (blank: none)", "float", None),
                Param("decimals", "Decimals", "int", 2),
            ),
        ),
        Strategy(
            "sequence",
            "Sequence",
            frozenset({Category.INTEGER}),
            (Param("start", "Start", "int", 1), Param("step", "Step", "int", 1)),
        ),
        Strategy(
            "choice",
            "One of a list",
            frozenset(TEXTUAL | NUMERIC | {Category.ENUM}),
            (Param("values", "Values (comma separated, value:weight)", "text", ""),),
        ),
        Strategy(
            "state",
            "State that lasts a while (machine state)",
            frozenset(TEXTUAL | NUMERIC | {Category.ENUM}),
            (
                Param(
                    "values",
                    "States (comma separated, value:weight)",
                    "text",
                    "running:70,idle:20,fault:5,maintenance:5",
                ),
                Param("avg_rows", "Average rows before it changes", "int", 20),
                Param("group_by", "Separate state per (column)", "column", ""),
            ),
        ),
        Strategy(
            "boolean",
            "True / false",
            frozenset({Category.BOOLEAN, Category.INTEGER}),
            (Param("true_pct", "% true", "int", 50),),
        ),
        Strategy(
            "recent",
            "Random moment in the past",
            TEMPORAL,
            (Param("days", "Days back", "int", 30),),
        ),
        Strategy(
            "timeseries",
            "Time series ending now",
            TEMPORAL,
            (Param("interval", "Seconds between rows", "int", 60),),
        ),
        Strategy("time", "Random time of day", frozenset({Category.TIME})),
        Strategy("uuid", "UUID v4", frozenset({Category.UUID} | TEXTUAL)),
        Strategy(
            "foreign_key",
            "Existing value from the referenced table",
            ALL,
            (
                Param("distribution", "Rows per parent", "choice", "uniform", FK_DISTRIBUTIONS),
                Param("skew", "Skew (higher = more concentrated)", "float", 1.0),
                Param("parents_pct", "% of parents that get rows", "float", 100.0),
                Param("min_per_parent", "Min rows per parent", "int", 0),
                Param("max_per_parent", "Max rows per parent (0 = no limit)", "int", 0),
            ),
        ),
        Strategy("json", "Small JSON object", frozenset({Category.JSON, Category.TEXT})),
        Strategy(
            "bytes",
            "Random bytes",
            frozenset({Category.BINARY}),
            (Param("size", "Size", "int", 16),),
        ),
    ]
}


def strategies_for(category: Category, *, has_fk: bool, nullable: bool) -> list[Strategy]:
    result = []
    for s in STRATEGIES.values():
        if s.key == "foreign_key" and not has_fk:
            continue
        if s.key == "null" and not nullable:
            continue
        if s.categories is None or category in s.categories:
            result.append(s)
    return result


def default_params(strategy_key: str) -> dict[str, object]:
    return {p.key: p.default for p in STRATEGIES[strategy_key].params}


def parse_params(
    strategy_key: str,
    raw: dict[str, str],
    fallback: dict[str, object] | None = None,
) -> dict[str, object]:
    """Convert raw form strings to typed params; blanks take ``fallback`` or the defaults.

    Raises ValueError with a readable message on invalid input.
    """
    strategy = STRATEGIES[strategy_key]
    out: dict[str, object] = {}
    for p in strategy.params:
        value = (raw.get(p.key) or "").strip()
        if value == "":
            out[p.key] = (fallback or {}).get(p.key, p.default)
            continue
        if p.kind == "int":
            try:
                out[p.key] = int(value)
            except ValueError:
                raise ValueError(f"{p.label} must be a whole number.") from None
        elif p.kind == "float":
            try:
                out[p.key] = float(value)
            except ValueError:
                raise ValueError(f"{p.label} must be a number.") from None
        elif p.kind == "choice":
            allowed = {k for k, _ in p.choices}
            if value not in allowed:
                raise ValueError(f"Unknown {p.label.lower()}: {value}")
            out[p.key] = value
        else:
            out[p.key] = value
    validate_params(strategy_key, out)
    return out


def validate_params(strategy_key: str, params: dict[str, object]) -> None:
    low, high = params.get("min"), params.get("max")
    if low is not None and high is not None and low > high:  # type: ignore[operator]
        raise ValueError("Min must be lower than or equal to max.")
    if strategy_key == "pattern" and not str(params["pattern"]).strip():
        raise ValueError("Give a pattern, for example ??-#####.")
    if strategy_key in {"choice", "state"}:
        weighted_values(params["values"])  # raises on an empty list or bad weights
    if strategy_key == "boolean" and not 0 <= int(params["true_pct"]) <= 100:  # type: ignore[arg-type]
        raise ValueError("% true must be between 0 and 100.")
    if "decimals" in params and not 0 <= int(params["decimals"]) <= 10:  # type: ignore[arg-type]
        raise ValueError("Decimals must be between 0 and 10.")
    if strategy_key == "walk" and float(params["step"]) <= 0:  # type: ignore[arg-type]
        raise ValueError("Max change per row must be positive.")
    if "spike_pct" in params and not 0 <= float(params["spike_pct"]) <= 100:  # type: ignore[arg-type]
        raise ValueError("% of spikes must be between 0 and 100.")
    if strategy_key == "counter":
        low, high = float(params["min_increase"]), float(params["max_increase"])  # type: ignore[arg-type]
        if low < 0 or high < low:
            raise ValueError("Increases must be 0 or more, with min lower than or equal to max.")
    if strategy_key == "cycle":
        if float(params["period_hours"]) <= 0:  # type: ignore[arg-type]
            raise ValueError("Period must be positive.")
        if float(params["noise"]) < 0:  # type: ignore[arg-type]
            raise ValueError("Noise cannot be negative.")
    if strategy_key == "correlated":
        if not str(params["source"] or "").strip():
            raise ValueError("Choose the column it follows.")
        if float(params["noise"]) < 0:  # type: ignore[arg-type]
            raise ValueError("Noise cannot be negative.")
        if str(params["map"] or "").strip():
            number_map(params["map"])  # raises on a value without a number
    if strategy_key == "normal" and float(params["stddev"]) < 0:  # type: ignore[arg-type]
        raise ValueError("Spread cannot be negative.")
    if strategy_key == "state" and int(params["avg_rows"]) < 1:  # type: ignore[arg-type]
        raise ValueError("Average rows before it changes must be at least 1.")
    if strategy_key in {"recent"} and int(params["days"]) < 0:  # type: ignore[arg-type]
        raise ValueError("Days back cannot be negative.")
    if strategy_key == "timeseries" and int(params["interval"]) <= 0:  # type: ignore[arg-type]
        raise ValueError("Seconds between rows must be positive.")
    if strategy_key == "foreign_key":
        if float(params["skew"]) <= 0:  # type: ignore[arg-type]
            raise ValueError("Skew must be above 0.")
        if not 0 < float(params["parents_pct"]) <= 100:  # type: ignore[arg-type]
            raise ValueError("% of parents that get rows must be above 0 and at most 100.")
        low, high = int(params["min_per_parent"]), int(params["max_per_parent"])  # type: ignore[call-overload]
        if low < 0 or high < 0:
            raise ValueError("Rows per parent cannot be negative.")
        if high and low > high:
            raise ValueError("Min rows per parent must be lower than or equal to max.")
    if strategy_key == "bytes" and not 1 <= int(params["size"]) <= 4096:  # type: ignore[arg-type]
        raise ValueError("Size must be between 1 and 4096.")


def weighted_values(raw: object) -> list[tuple[str, float]]:
    """Parse ``"a:70,b:20,c"`` into values and weights (1 when not given).

    A part whose text after the last ``:`` is not a number is a plain value (URLs keep
    working). A value that itself ends in ``:number``, such as the time ``08:30``, needs its
    weight written out: ``08:30:1``. Raises ValueError on an empty list or a bad weight.
    """
    out: list[tuple[str, float]] = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        value, weight = part, 1.0
        head, sep, tail = part.rpartition(":")
        if sep and head.strip():
            try:
                weight = float(tail)
            except ValueError:
                pass
            else:
                value = head.strip()
                if weight < 0:
                    raise ValueError(f"Weight of {value} cannot be negative.")
        out.append((value, weight))
    if not out:
        raise ValueError("Give at least one value.")
    if not sum(w for _, w in out) > 0:
        raise ValueError("At least one weight must be above 0.")
    return out


def number_map(raw: object) -> dict[str, float]:
    """Parse ``"running:45,idle:5,fault:0"`` into the number of each value.

    Like ``weighted_values``, the number is after the last ``:``, so ``08:30:1`` maps
    ``08:30``. Numbers may be negative. Raises ValueError when a part has no number.
    """
    out: dict[str, float] = {}
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        head, sep, tail = part.rpartition(":")
        try:
            number = float(tail) if sep and head.strip() else None
        except ValueError:
            number = None
        if number is None:
            raise ValueError(f"Give a number for {part}, for example {part}:10.")
        out[head.strip()] = number
    return out
