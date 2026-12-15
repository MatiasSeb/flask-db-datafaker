"""Pick a sensible default strategy for a column from its name and type."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from datafaker.db.introspect import Category, ColumnInfo
from datafaker.generate.strategies import default_params


@dataclass
class ColumnPlan:
    column: ColumnInfo
    strategy: str
    params: dict[str, object] = field(default_factory=dict)
    null_pct: int = 0


def _tokens(name: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return {t for t in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if t}


# (tokens that trigger it, strategy, params). First match wins, so order matters.
_SENSOR_RULES: list[tuple[set[str], str, dict[str, object]]] = [
    ({"temp", "temperature", "temperatura"}, "walk", {"min": 15, "max": 95, "step": 0.8}),
    ({"rpm", "rev", "revolutions"}, "walk", {"min": 0, "max": 3600, "step": 40, "decimals": 0}),
    ({"wind", "viento"}, "walk", {"min": 0, "max": 30, "step": 0.6}),
    ({"speed", "velocity", "velocidad"}, "walk", {"min": 0, "max": 120, "step": 2}),
    ({"pressure", "presion", "bar", "psi"}, "walk", {"min": 0.8, "max": 10, "step": 0.1}),
    ({"humidity", "humedad"}, "walk", {"min": 20, "max": 90, "step": 1}),
    ({"voltage", "volt", "volts", "voltaje"}, "walk", {"min": 210, "max": 240, "step": 0.5}),
    (
        {"current", "amps", "ampere", "amperage", "corriente"},
        "walk",
        {"min": 0, "max": 50, "step": 0.5},
    ),
    ({"power", "kw", "watts", "potencia"}, "walk", {"min": 0, "max": 500, "step": 5}),
    ({"flow", "caudal"}, "walk", {"min": 0, "max": 100, "step": 1.5}),
    ({"vibration", "vibracion"}, "walk", {"min": 0, "max": 10, "step": 0.2}),
    ({"level", "nivel", "percent", "pct"}, "walk", {"min": 0, "max": 100, "step": 1}),
]

_NUMBER_RULES: list[tuple[set[str], str, dict[str, object]]] = [
    (
        {"price", "amount", "total", "cost", "precio", "monto", "subtotal"},
        "float_range",
        {"min": 1, "max": 1000, "decimals": 2},
    ),
    ({"qty", "quantity", "count", "stock", "cantidad"}, "int_range", {"min": 0, "max": 100}),
    ({"age", "edad"}, "int_range", {"min": 18, "max": 90}),
    ({"year", "anio"}, "int_range", {"min": 2000, "max": 2026}),
    ({"rating", "stars", "score"}, "int_range", {"min": 1, "max": 5}),
    ({"lat", "latitude", "latitud"}, "float_range", {"min": -90, "max": 90, "decimals": 6}),
    (
        {"lon", "lng", "longitude", "longitud"},
        "float_range",
        {"min": -180, "max": 180, "decimals": 6},
    ),
]

# (tokens, faker provider). Checked for string and text columns.
_TEXT_RULES: list[tuple[set[str], str]] = [
    ({"email", "mail", "correo"}, "email"),
    ({"username", "login", "user", "usuario"}, "user_name"),
    ({"first", "firstname", "nombre"}, "first_name"),
    ({"last", "lastname", "surname", "apellido"}, "last_name"),
    ({"phone", "mobile", "tel", "telefono", "celular"}, "phone_number"),
    ({"street"}, "street_address"),
    ({"address", "direccion"}, "address"),
    ({"city", "ciudad"}, "city"),
    ({"state", "region", "province", "provincia"}, "state"),
    ({"zip", "postcode", "postal"}, "postcode"),
    ({"company", "empresa", "organization", "org"}, "company"),
    ({"job", "position", "cargo"}, "job"),
    ({"url", "website", "link", "homepage"}, "url"),
    ({"domain", "host", "hostname"}, "domain_name"),
    ({"ip", "ipv4", "ip_address"}, "ipv4"),
    ({"mac"}, "mac_address"),
    ({"agent", "useragent"}, "user_agent"),
    ({"color", "colour"}, "color_name"),
    ({"currency", "moneda"}, "currency_code"),
    ({"iban"}, "iban"),
    ({"plate", "patente"}, "license_plate"),
    ({"slug"}, "slug"),
    ({"file", "filename", "archivo"}, "file_name"),
    ({"hash", "password", "token", "digest"}, "sha256"),
    ({"title", "subject", "titulo"}, "sentence"),
    (
        {
            "description",
            "desc",
            "notes",
            "note",
            "comment",
            "bio",
            "body",
            "summary",
            "descripcion",
            "comentario",
        },
        "paragraph",
    ),
    ({"name", "fullname"}, "name"),
]


def suggest(col: ColumnInfo) -> ColumnPlan:
    """Return the default plan for a column."""
    plan = _suggest(col)
    if plan.strategy not in {"db_default", "null"}:
        merged = default_params(plan.strategy)
        merged.update(plan.params)
        plan.params = merged
    return plan


def _suggest(col: ColumnInfo) -> ColumnPlan:
    tokens = _tokens(col.name)
    cat = col.category

    if col.generated_by_db:
        return ColumnPlan(col, "db_default")
    if col.foreign_key:
        return ColumnPlan(col, "foreign_key")
    if col.primary_key and cat is Category.INTEGER:
        return ColumnPlan(col, "sequence")
    if cat is Category.UUID or (
        cat in {Category.STRING, Category.TEXT} and tokens & {"uuid", "guid"}
    ):
        return ColumnPlan(col, "uuid")
    if cat is Category.ENUM:
        return ColumnPlan(col, "choice", {"values": ",".join(col.enum_values)})
    if cat is Category.BOOLEAN or (cat is Category.INTEGER and _is_flag(tokens)):
        return ColumnPlan(col, "boolean")

    if cat in {Category.INTEGER, Category.FLOAT, Category.DECIMAL}:
        for keys, strategy, params in _SENSOR_RULES + _NUMBER_RULES:
            if tokens & keys:
                params = dict(params)
                if cat is Category.INTEGER:
                    if strategy == "float_range":
                        strategy = "int_range"
                        params.pop("decimals", None)
                    elif strategy == "walk":
                        params["decimals"] = 0
                return ColumnPlan(col, strategy, _fit_decimal(col, params))
        if cat is Category.INTEGER:
            return ColumnPlan(col, "int_range", {"min": 0, "max": 1000})
        return ColumnPlan(col, "float_range", _fit_decimal(col, {"min": 0, "max": 1000}))

    if cat in {Category.DATE, Category.DATETIME}:
        if tokens & {"birth", "dob", "birthday", "nacimiento"}:
            return ColumnPlan(col, "faker", {"provider": "date_of_birth"})
        if tokens & {"timestamp", "ts", "time", "reading", "measured", "sampled"}:
            return ColumnPlan(col, "timeseries")
        return ColumnPlan(col, "recent")
    if cat is Category.TIME:
        return ColumnPlan(col, "time")
    if cat is Category.JSON:
        return ColumnPlan(col, "json")
    if cat is Category.BINARY:
        return ColumnPlan(col, "bytes", {"size": min(col.length or 16, 64)})

    if cat in {Category.STRING, Category.TEXT}:
        if col.json_text:
            return ColumnPlan(col, "json")
        if tokens & {"status", "estado"}:
            return ColumnPlan(col, "choice", {"values": "active,inactive,pending"})
        if tokens & {"country", "pais"}:
            short = col.length is not None and col.length <= 3
            return ColumnPlan(col, "faker", {"provider": "country_code" if short else "country"})
        if tokens & {"code", "serial", "sku", "ref", "reference", "codigo", "folio"}:
            pattern = "??-#####"
            if col.length is not None and col.length < len(pattern):
                pattern = "#" * col.length
            return ColumnPlan(col, "pattern", {"pattern": pattern})
        for keys, provider in _TEXT_RULES:
            if tokens & keys:
                return ColumnPlan(col, "faker", {"provider": provider})
        if cat is Category.TEXT:
            return ColumnPlan(col, "faker", {"provider": "paragraph"})
        if col.length is not None and col.length < 10:
            return ColumnPlan(col, "faker", {"provider": "word"})
        return ColumnPlan(col, "faker", {"provider": "sentence"})

    # Types we cannot generate (intervals, geometry, network types without a name hint...).
    return ColumnPlan(col, "null" if col.nullable else "db_default")


def _is_flag(tokens: set[str]) -> bool:
    return bool(tokens & {"is", "has", "enabled", "active", "flag", "deleted", "activo"})


def _fit_decimal(col: ColumnInfo, params: dict[str, object]) -> dict[str, object]:
    """Keep ranges inside NUMERIC(p, s) so inserts do not overflow."""
    if col.category is not Category.DECIMAL or col.precision is None:
        return params
    scale = col.scale or 0
    limit = 10 ** (col.precision - scale) - 1
    out = dict(params)
    out["decimals"] = min(int(out.get("decimals", 2)), scale)
    if "max" in out:
        out["max"] = min(float(out["max"]), float(limit))
    if "min" in out:
        out["min"] = max(float(out["min"]), -float(limit))
        if out["min"] > out.get("max", out["min"]):
            out["min"] = 0.0
    return out
