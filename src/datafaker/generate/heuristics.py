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


Rule = tuple[set[str], str, dict[str, object]]

_TEMP = {"temp", "temperature", "temperatura"}
_MACHINE = {
    "machine", "maquina", "equipment", "equipo", "device", "dispositivo", "pump", "bomba",
    "motor", "engine", "compressor", "compresor", "conveyor", "cinta", "line", "linea",
    "valve", "valvula", "robot", "press", "prensa", "saw", "sierra", "turbine", "turbina",
    "generator", "generador", "boiler", "caldera", "furnace", "horno", "kiln", "mill",
    "molino", "crane", "grua", "vehicle", "vehiculo", "truck", "camion", "server",
    "servidor", "node", "nodo", "sensor", "operating", "operational", "operation",
    "operacion", "run", "running", "production", "produccion",
}  # fmt: skip
_STATUS = {"status", "state", "estado", "mode", "modo", "condition", "condicion"}

# Rules that need a token from each of two sets, e.g. "ambient" and "temperature".
# (first set, second set, strategy, params). Checked before the single-token rules.
_PAIR_RULES: list[tuple[set[str], set[str], str, dict[str, object]]] = [
    (
        {"ambient", "outdoor", "outside", "exterior", "ambiente", "weather", "clima", "air"},
        _TEMP,
        "cycle",
        {"min": 4, "max": 28, "peak_hour": 15, "noise": 0.4},
    ),
    (
        {"ambient", "outdoor", "outside", "exterior", "ambiente", "weather", "clima", "air"},
        {"humidity", "humedad", "rh"},
        "cycle",
        {"min": 35, "max": 90, "peak_hour": 5, "noise": 1.5},
    ),
    (
        {"run", "running", "operating", "engine", "motor", "uso", "funcionamiento"},
        {"hours", "hrs", "horas"},
        "counter",
        {"min_increase": 0, "max_increase": 0.1},
    ),
]

# (tokens that trigger it, strategy, params). First match wins, so order matters:
# specific names come before generic ones ("battery_level" is a battery, not a level).
_SENSOR_RULES: list[Rule] = [
    # Meters that only go up.
    (
        {"kwh", "mwh", "energy", "energia", "kvarh"},
        "counter",
        {"min_increase": 0, "max_increase": 2.5},
    ),
    (
        {"odometer", "odometro", "mileage", "kilometraje"},
        "counter",
        {"start": 1000, "min_increase": 0, "max_increase": 0.8, "decimals": 1},
    ),
    (
        {"hourmeter", "horometro", "runtime", "uptime"},
        "counter",
        {"min_increase": 0, "max_increase": 0.1},
    ),
    (
        {"accumulated", "acumulado", "cumulative", "totalizer", "totalizador", "totalized"},
        "counter",
        {"min_increase": 0, "max_increase": 5},
    ),
    (
        {"produced", "pieces", "piezas", "cycles", "ciclos", "strokes"},
        "counter",
        {"min_increase": 0, "max_increase": 3, "decimals": 0},
    ),
    # Signals that follow the time of day.
    (
        {"irradiance", "irradiation", "radiation", "solar", "ghi", "radiacion", "pv"},
        "cycle",
        {"min": 0, "max": 1000, "shape": "daylight", "peak_hour": 13, "noise": 25},
    ),
    (
        {"occupancy", "ocupacion", "traffic", "trafico", "visitors", "visitas", "footfall"},
        "cycle",
        {"min": 0, "max": 100, "shape": "daylight", "peak_hour": 14, "noise": 4},
    ),
    (
        {"passengers", "pasajeros", "riders", "aforo"},
        "cycle",
        {"min": 0, "max": 100, "shape": "daylight", "peak_hour": 13, "noise": 4},
    ),
    (
        {"load", "demand", "demanda", "consumption", "consumo"},
        "cycle",
        {"min": 30, "max": 100, "peak_hour": 19, "noise": 2},
    ),
    # Health and wearables.
    ({"heart", "bpm", "pulse", "pulso"}, "walk", {"min": 55, "max": 140, "step": 2}),
    (
        {"spo2", "saturation", "saturacion"},
        "walk",
        {"min": 92, "max": 100, "step": 0.3, "decimals": 1},
    ),
    ({"body", "corporal"}, "walk", {"min": 36, "max": 38.5, "step": 0.05}),
    ({"glucose", "glucosa", "glycemia", "glicemia"}, "walk", {"min": 70, "max": 180, "step": 3}),
    ({"systolic", "sistolica"}, "walk", {"min": 100, "max": 150, "step": 2, "decimals": 0}),
    ({"diastolic", "diastolica"}, "walk", {"min": 60, "max": 95, "step": 1.5, "decimals": 0}),
    (
        {"respiratory", "respiration", "breaths", "respiratoria"},
        "walk",
        {"min": 12, "max": 22, "step": 0.5, "decimals": 0},
    ),
    # Electrical.
    (
        {"pf", "cosphi", "factor"},
        "walk",
        {"min": 0.8, "max": 1, "step": 0.005, "decimals": 3},
    ),
    (
        {"frequency", "frecuencia", "hz"},
        "walk",
        {"min": 49.8, "max": 50.2, "step": 0.01, "decimals": 3},
    ),
    ({"torque"}, "walk", {"min": 0, "max": 500, "step": 5}),
    ({"battery", "bateria", "soc"}, "walk", {"min": 20, "max": 100, "step": 0.3, "decimals": 1}),
    ({"fuel", "combustible"}, "walk", {"min": 0, "max": 100, "step": 0.4, "decimals": 1}),
    # Environment, water and agriculture.
    ({"soil", "suelo", "moisture"}, "walk", {"min": 10, "max": 60, "step": 0.4}),
    ({"ph"}, "walk", {"min": 6.5, "max": 8.5, "step": 0.03}),
    ({"co2"}, "walk", {"min": 400, "max": 1500, "step": 15, "decimals": 0}),
    (
        {"pm25", "pm2", "pm10", "particulate", "particulas", "aqi", "dust", "polvo"},
        "walk",
        {"min": 0, "max": 150, "step": 3, "decimals": 1},
    ),
    ({"voc", "tvoc"}, "walk", {"min": 0, "max": 1000, "step": 20, "decimals": 0}),
    ({"ozone", "o3", "ozono"}, "walk", {"min": 0, "max": 120, "step": 2, "decimals": 1}),
    ({"oxygen", "oxigeno", "o2"}, "walk", {"min": 4, "max": 12, "step": 0.1}),
    ({"turbidity", "turbidez", "ntu"}, "walk", {"min": 0, "max": 10, "step": 0.2}),
    (
        {"conductivity", "conductividad", "tds"},
        "walk",
        {"min": 100, "max": 2000, "step": 20, "decimals": 0},
    ),
    ({"salinity", "salinidad"}, "walk", {"min": 0, "max": 40, "step": 0.2}),
    ({"chlorine", "cloro"}, "walk", {"min": 0, "max": 4, "step": 0.05}),
    (
        {"rain", "rainfall", "precipitation", "lluvia", "precipitacion"},
        "walk",
        {"min": 0, "max": 20, "step": 0.5, "decimals": 1},
    ),
    (
        {"noise", "decibels", "db", "dba", "ruido", "sound", "sonido"},
        "walk",
        {"min": 30, "max": 110, "step": 1.5, "decimals": 1},
    ),
    (
        {"lux", "illuminance", "luminosidad", "light", "luz", "iluminancia"},
        "walk",
        {"min": 0, "max": 2000, "step": 25, "decimals": 0},
    ),
    ({"ndvi"}, "walk", {"min": 0.1, "max": 0.9, "step": 0.01, "decimals": 3}),
    (
        {"direction", "direccion", "heading", "bearing", "rumbo", "azimuth"},
        "walk",
        {"min": 0, "max": 359, "step": 8, "decimals": 0},
    ),
    # IT and telecom.
    ({"cpu", "processor", "procesador"}, "walk", {"min": 0, "max": 100, "step": 3, "decimals": 1}),
    (
        {"memory", "mem", "ram", "disk", "disco", "storage", "swap"},
        "walk",
        {"min": 0, "max": 100, "step": 1, "decimals": 1},
    ),
    (
        {"latency", "ping", "latencia", "rtt"},
        "walk",
        {"min": 5, "max": 300, "step": 8, "decimals": 1},
    ),
    ({"rssi", "dbm", "signal", "senal"}, "walk", {"min": -100, "max": -40, "step": 1.5}),
    (
        {"bandwidth", "throughput", "mbps", "bitrate"},
        "walk",
        {"min": 0, "max": 1000, "step": 20, "decimals": 1},
    ),
    # Process and production.
    (
        {"efficiency", "eficiencia", "oee", "yield", "rendimiento"},
        "walk",
        {"min": 60, "max": 99, "step": 0.5, "decimals": 1},
    ),
    ({"depth", "profundidad"}, "walk", {"min": 0, "max": 500, "step": 2}),
    (
        {"altitude", "altitud", "elevation", "elevacion"},
        "walk",
        {"min": 0, "max": 3000, "step": 10, "decimals": 0},
    ),
    # Generic sensors, after the specific ones.
    (_TEMP, "walk", {"min": 15, "max": 95, "step": 0.8}),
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
    ({"gas", "methane", "metano", "ch4", "lel"}, "walk", {"min": 0, "max": 1000, "step": 10}),
    ({"level", "nivel", "percent", "pct"}, "walk", {"min": 0, "max": 100, "step": 1}),
    # Measurements of parts and people: values around a target.
    (
        {"thickness", "espesor", "diameter", "diametro", "width", "ancho", "length", "largo"},
        "normal",
        {"mean": 100, "stddev": 1.5},
    ),
    ({"height", "estatura", "talla"}, "normal", {"mean": 170, "stddev": 9, "decimals": 1}),
    ({"weight", "peso", "mass", "masa"}, "normal", {"mean": 70, "stddev": 12, "decimals": 1}),
]

_NUMBER_RULES: list[Rule] = [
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

# (tokens, strategy, params) for string and text columns, before the Faker providers.
_TEXT_CHOICE_RULES: list[Rule] = [
    ({"shift", "turno"}, "choice", {"values": "A,B,C"}),
    (
        {"severity", "severidad", "priority", "prioridad", "criticality", "criticidad"},
        "choice",
        {"values": "low:50,medium:30,high:15,critical:5"},
    ),
    (
        {"quality", "calidad", "grade", "grado"},
        "choice",
        {"values": "A:70,B:20,C:7,reject:3"},
    ),
    ({"batch", "lote", "lot"}, "pattern", {"pattern": "L-######"}),
    ({"operator", "operador", "technician", "tecnico", "driver", "conductor"}, "faker",
     {"provider": "name"}),
]  # fmt: skip

# Alarms and faults: flags that are rarely on.
_ALERT = {"alarm", "alarma", "fault", "falla", "alert", "alerta", "anomaly", "anomalia"}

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
        if tokens & _ALERT:
            return ColumnPlan(col, "boolean", {"true_pct": 3})
        return ColumnPlan(col, "boolean")
    machine_state = bool(tokens & _STATUS and tokens & _MACHINE)
    if machine_state and cat in {Category.STRING, Category.TEXT, Category.INTEGER}:
        values = MACHINE_STATES if cat is not Category.INTEGER else MACHINE_STATE_CODES
        return ColumnPlan(col, "state", {"values": values})

    if cat in {Category.INTEGER, Category.FLOAT, Category.DECIMAL}:
        for keys, strategy, params in _numeric_rules(tokens):
            if tokens & keys:
                params = dict(params)
                if cat is Category.INTEGER:
                    if strategy == "float_range":
                        strategy = "int_range"
                        params.pop("decimals", None)
                    elif "decimals" in default_params(strategy):
                        params["decimals"] = 0
                return ColumnPlan(col, strategy, _fit_decimal(col, params))
        if cat is Category.INTEGER:
            return ColumnPlan(col, "int_range", {"min": 0, "max": 1000})
        return ColumnPlan(col, "float_range", _fit_decimal(col, {"min": 0, "max": 1000}))

    if cat in {Category.DATE, Category.DATETIME}:
        if tokens & {"birth", "dob", "birthday", "nacimiento"}:
            return ColumnPlan(col, "faker", {"provider": "date_of_birth"})
        if tokens & {
            "timestamp", "ts", "time", "reading", "measured", "sampled",
            "lectura", "medicion", "muestreo", "registro",
        }:  # fmt: skip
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
        for keys, strategy, params in _TEXT_CHOICE_RULES:
            if tokens & keys:
                if strategy == "pattern" and col.length is not None and col.length < 8:
                    params = {"pattern": "#" * col.length}
                return ColumnPlan(col, strategy, dict(params))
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


MACHINE_STATES = "running:70,idle:20,fault:5,maintenance:5"
MACHINE_STATE_CODES = "1:70,0:20,2:5,3:5"  # 1 running, 0 idle, 2 fault, 3 maintenance


def _numeric_rules(tokens: set[str]) -> list[Rule]:
    """Rules to try for a numeric column, two-token rules first."""
    pairs = [(a | b, s, p) for a, b, s, p in _PAIR_RULES if tokens & a and tokens & b]
    return pairs + _SENSOR_RULES + _NUMBER_RULES


def _is_flag(tokens: set[str]) -> bool:
    flags = {"is", "has", "enabled", "active", "flag", "deleted", "activo"}
    return bool(tokens & (flags | _ALERT))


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
