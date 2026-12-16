"""HTTP routes: pick an engine, connect, browse tables and columns."""

from __future__ import annotations

import io
import json
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from datafaker.db.engines import (
    DEFAULT_MSSQL_DRIVER,
    ENGINES,
    EngineKind,
    ServerCredentials,
    build_server_url,
    build_sqlite_url,
    database_enforces_read_only,
    make_engine,
)
from datafaker.db.introspect import ColumnInfo, TableInfo, describe_table, list_tables
from datafaker.db.registry import Connection, ConnectionRegistry
from datafaker.generate.export import (
    ExportFile,
    ExportFormat,
    TableRequest,
    format_choices,
)
from datafaker.generate.export import (
    export as export_dataset,
)
from datafaker.generate.generator import LOCALES, GenerationError
from datafaker.generate.heuristics import ColumnPlan, suggest
from datafaker.generate.planfile import PlanFileError, dump_plans, loads_plan, with_overrides
from datafaker.generate.quality import (
    COLUMN_ISSUES,
    QualityError,
    QualitySettings,
    Target,
    parse_quality,
    quality_report,
)
from datafaker.generate.runner import build_generator, insert_rows, reflect
from datafaker.generate.sandbox import create_sandbox, new_sqlite_url
from datafaker.generate.sinks import SinkError, make_sink
from datafaker.generate.strategies import STRATEGIES, Strategy, parse_params, strategies_for
from datafaker.generate.stream import StreamError, StreamManager
from datafaker.web.forms import (
    EmptyForm,
    ExportForm,
    GenerateForm,
    SandboxForm,
    ServerConnectionForm,
    SQLiteConnectionForm,
)

PREVIEW_ROWS = 10

bp = Blueprint("web", __name__)

SESSION_KEY = "connection_id"


def _registry() -> ConnectionRegistry:
    return current_app.extensions["datafaker.connections"]


def _streams() -> StreamManager:
    return current_app.extensions["datafaker.streams"]


def _close_current_connection() -> None:
    conn_id = session.pop(SESSION_KEY, None)
    _streams().stop_for_connection(conn_id)
    _registry().remove(conn_id)


def _current_connection() -> Connection | None:
    return _registry().get(session.get(SESSION_KEY))


def _require_connection() -> Connection:
    conn = _current_connection()
    if conn is None:
        flash("Connect to a database first.", "warning")
        abort(redirect(url_for("web.index")))
    return conn


def _engine_kind(value: str) -> EngineKind:
    try:
        return EngineKind(value)
    except ValueError:
        abort(404)


@bp.app_context_processor
def inject_globals() -> dict[str, object]:
    conn = _current_connection()
    running = sum(1 for j in _streams().jobs(conn.id) if j.status == "running") if conn else 0
    return {
        "current_connection": conn,
        "disconnect_form": EmptyForm(),
        "running_streams": running,
    }


@bp.get("/")
def index():
    return render_template("index.html", engines=ENGINES.values())


@bp.route("/connect/<kind>", methods=["GET", "POST"])
def connect(kind: str):
    engine_kind = _engine_kind(kind)
    spec = ENGINES[engine_kind]
    is_sqlite = engine_kind is EngineKind.SQLITE
    form = SQLiteConnectionForm() if is_sqlite else ServerConnectionForm()
    if not is_sqlite and not form.is_submitted():
        form.port.data = spec.default_port
        form.odbc_driver.data = DEFAULT_MSSQL_DRIVER

    if form.validate_on_submit():
        read_only = bool(form.read_only.data)
        try:
            if is_sqlite:
                url = build_sqlite_url(form.path.data, read_only=read_only)
            else:
                url = build_server_url(
                    engine_kind,
                    ServerCredentials(
                        host=form.host.data.strip(),
                        port=form.port.data,
                        username=form.username.data,
                        password=form.password.data or "",
                        database=form.database.data.strip(),
                        odbc_driver=(form.odbc_driver.data or DEFAULT_MSSQL_DRIVER).strip(),
                        trust_server_certificate=form.trust_server_certificate.data,
                    ),
                )
            engine = make_engine(url, current_app.config["CONNECT_TIMEOUT"], read_only=read_only)
            ping = "SELECT 1 FROM DUAL" if engine_kind is EngineKind.ORACLE else "SELECT 1"
            with engine.connect() as db:
                db.execute(text(ping))
        except FileNotFoundError as exc:
            form.path.errors.append(str(exc))
        except ModuleNotFoundError as exc:
            flash(
                f"The driver for {spec.label} is not installed ({exc.name}). "
                f'Install it with: pip install "flask-db-datafaker[{spec.extra}]"',
                "error",
            )
        except SQLAlchemyError as exc:
            reason = getattr(exc, "orig", None) or exc
            flash(f"Could not connect: {reason}", "error")
        else:
            _close_current_connection()
            label = f"{spec.label} · {url.render_as_string(hide_password=True)}"
            conn = _registry().add(engine, label, read_only=read_only)
            session[SESSION_KEY] = conn.id
            if not read_only:
                flash("Connected.", "success")
            elif database_enforces_read_only(url):
                flash("Connected read-only: the database itself will refuse any write.", "success")
            else:
                flash(
                    f"Connected read-only. {spec.label} has no session-wide read-only switch, "
                    "so datafaker blocks writes itself; a read-only database user is safer.",
                    "warning",
                )
            return redirect(url_for("web.tables"))

    return render_template("connect.html", spec=spec, form=form, is_sqlite=is_sqlite)


@bp.post("/disconnect")
def disconnect():
    form = EmptyForm()
    if form.validate_on_submit():
        _close_current_connection()
        flash("Disconnected. Running streams were stopped.", "success")
    return redirect(url_for("web.index"))


@bp.get("/tables")
def tables():
    conn = _require_connection()
    try:
        names = list_tables(conn.engine)
    except SQLAlchemyError as exc:
        flash(f"Could not read tables: {getattr(exc, 'orig', None) or exc}", "error")
        names = []
    return render_template("tables.html", tables=names)


def _options(col: ColumnInfo) -> list[Strategy]:
    return strategies_for(col.category, has_fk=bool(col.foreign_key), nullable=col.nullable)


def _plans_from_form(info: TableInfo) -> tuple[list[ColumnPlan], dict[str, str]]:
    """Read the per-column strategy fields. Returns plans and per-column error messages."""
    plans: list[ColumnPlan] = []
    errors: dict[str, str] = {}
    for i, col in enumerate(info.columns):
        base = suggest(col)
        allowed = {
            s.key
            for s in strategies_for(
                col.category, has_fk=bool(col.foreign_key), nullable=col.nullable
            )
        }
        allowed.add("db_default")
        key = request.form.get(f"c{i}-strategy", base.strategy)
        if key not in allowed:
            errors[col.name] = "This option does not fit the column type."
            plans.append(base)
            continue
        raw = {p.key: request.form.get(f"c{i}-{p.key}", "") for p in STRATEGIES[key].params}
        fallback = base.params if key == base.strategy else None
        try:
            params = parse_params(key, raw, fallback)
        except ValueError as exc:
            errors[col.name] = str(exc)
            params = dict(fallback or {})
        null_pct = 0
        if col.nullable:
            try:
                null_pct = int(request.form.get(f"c{i}-null_pct") or 0)
            except ValueError:
                errors[col.name] = "% NULL must be a whole number."
            if not 0 <= null_pct <= 100:
                errors[col.name] = "% NULL must be between 0 and 100."
        plans.append(ColumnPlan(col, key, params, null_pct))
    return plans, errors


@bp.route("/tables/<path:name>", methods=["GET", "POST"])
def table_detail(name: str):
    conn = _require_connection()
    try:
        info = describe_table(conn.engine, name)
    except LookupError:
        abort(404)
    except SQLAlchemyError as exc:
        flash(f"Could not read table: {getattr(exc, 'orig', None) or exc}", "error")
        return redirect(url_for("web.tables"))

    form = GenerateForm()
    form.locale.choices = list(LOCALES.items())
    form.fmt.choices = format_choices()
    plans = [suggest(c) for c in info.columns]
    column_errors: dict[str, str] = {}
    preview: list[dict] | None = None
    preview_columns: list[str] = []
    quality_lines: list[str] = []

    if form.is_submitted() and form.load_plan.data:
        plans = _load_plan_file(form, info, plans)
    elif form.is_submitted():
        plans, column_errors = _plans_from_form(info)
        if form.validate() and not column_errors:
            try:
                quality = _quality_from_form(form, info)
                if form.download_plan.data:
                    return _download_plan(info, plans, form, quality)
                if form.export.data:
                    file = export_dataset(
                        conn.engine,
                        [TableRequest(info.name, form.rows.data, plans, quality)],
                        ExportFormat(form.fmt.data),
                        seed=form.seed.data,
                        locale=form.locale.data,
                    )
                    return _download(file)
                stream_to = (form.stream_to.data or "").strip()
                # A stream to Kafka or MQTT only reads the table, so read-only is fine.
                writes = form.insert.data or (form.stream.data and not stream_to)
                if conn.read_only and writes:
                    raise GenerationError(
                        "This connection is read-only: export a dataset or stream to "
                        "Kafka or MQTT instead."
                    )
                sink = make_sink(stream_to) if form.stream.data and stream_to else None
                generator = build_generator(
                    conn.engine,
                    info,
                    plans,
                    seed=form.seed.data,
                    locale=form.locale.data,
                    quality=quality,
                    # Kafka and MQTT messages have no constraints: every problem fits.
                    target=Target.FILE if sink else Target.DATABASE,
                )
                if form.stream.data:
                    job = _streams().start(
                        connection_id=conn.id,
                        engine=conn.engine,
                        info=info,
                        generator=generator,
                        rows_per_tick=form.tick_rows.data or 1,
                        interval=float(form.interval.data or 1),
                        sink=sink,
                    )
                    where = f"from {info.name} to {job.target}" if sink else f"into {info.name}"
                    flash(
                        f"Streaming {job.rows_per_tick} row(s) {where} every {job.interval:g} s.",
                        "success",
                    )
                    return redirect(url_for("web.streams"))
                if form.insert.data:
                    result = insert_rows(conn.engine, info, generator, form.rows.data)
                    flash(f"Inserted {result.inserted:,} rows into {result.table}.", "success")
                    for line in quality_report(generator.quality):
                        flash(f"Data quality: {line}.", "success")
                    return redirect(url_for("web.table_detail", name=name))
                preview_columns = generator.columns
                preview = generator.rows(min(PREVIEW_ROWS, form.rows.data), total=form.rows.data)
                quality_lines = quality_report(generator.quality)
            except (GenerationError, StreamError, SinkError) as exc:
                flash(str(exc), "error")
            except SQLAlchemyError as exc:
                flash(
                    f"The database rejected the rows: {getattr(exc, 'orig', None) or exc}", "error"
                )

    options = {c.name: _options(c) for c in info.columns}
    return render_template(
        "table.html",
        table=info,
        form=form,
        plans=plans,
        options=options,
        strategies=STRATEGIES,
        column_errors=column_errors,
        preview=preview,
        preview_columns=preview_columns,
        quality_lines=quality_lines,
        row_count=_count_rows(conn, info.name),
    )


MAX_PLAN_BYTES = 256 * 1024


def _load_plan_file(
    form: GenerateForm, info: TableInfo, plans: list[ColumnPlan]
) -> list[ColumnPlan]:
    """Settings of an uploaded plan file; on any problem, flash it and keep ``plans``."""
    upload = request.files.get(form.plan_file.name)
    if upload is None or not upload.filename:
        flash("Choose a plan file to load.", "error")
        return plans
    content = upload.read(MAX_PLAN_BYTES + 1)
    if len(content) > MAX_PLAN_BYTES:
        flash("That file is too big for a plan file.", "error")
        return plans
    source = Path(upload.filename).name
    try:
        plan = loads_plan(content, source=source)
        loaded = plan.plans_for(info)
    except PlanFileError as exc:
        flash(str(exc), "error")
        return plans
    if info.name not in plan.tables:
        flash(f"{source} has no settings for {info.name}, so the suggestions stay.", "error")
        return plans
    rows = plan.tables[info.name].rows
    if rows:
        _show(form.rows, rows)
    if plan.seed is not None:
        _show(form.seed, plan.seed)
    if plan.locale:
        _show(form.locale, plan.locale)
    if plan.stream_to(info.name):
        _show(form.stream_to, plan.stream_to(info.name))
    quality = plan.tables[info.name].quality or QualitySettings()
    _show(form.duplicate_pct, quality.duplicate_pct or None)
    for issue in COLUMN_ISSUES:
        _show(getattr(form, issue), quality.rates.get(issue))
    columns = {
        name: {k: rates.get(k) for k in COLUMN_ISSUES if rates.get(k) is not None}
        for name, rates in quality.columns.items()
    }
    _show(form.quality_columns, json.dumps(columns) if columns else "")
    if columns:
        flash(
            f"The per column data quality settings of {source} ({', '.join(columns)}) apply "
            "too; edit them in the file.",
            "success",
        )
    flash(f"Loaded the settings for {info.name} from {source}. Preview, then insert.", "success")
    return loaded


def _show(field, value: object) -> None:
    """Put ``value`` in a submitted field; WTForms renders what was posted unless cleared."""
    field.data = value
    field.raw_data = None


def _quality_from_form(form: GenerateForm | ExportForm, info: TableInfo | None):
    """Data quality settings of the form: table wide rates, and per column ones from a plan."""
    settings = None
    raw = getattr(form, "quality_columns", None)
    if raw is not None and raw.data:
        try:
            columns = json.loads(raw.data)
            settings = parse_quality({"columns": columns}, "data quality settings")
        except (ValueError, QualityError):
            raise GenerationError("The per column data quality settings are damaged.") from None
        unknown = set(settings.columns) - {c.name for c in info.columns} if info else set()
        if unknown:
            raise GenerationError(f"No column {', '.join(sorted(unknown))} in this table.")
    return with_overrides(settings, form.quality_rates())


def _download_plan(
    info: TableInfo,
    plans: list[ColumnPlan],
    form: GenerateForm,
    quality: QualitySettings | None = None,
):
    text = dump_plans(
        [(info, plans, form.rows.data)],
        seed=form.seed.data,
        locale=form.locale.data,
        stream_to={info.name: form.stream_to.data.strip()} if form.stream_to.data else None,
        quality={info.name: quality} if quality else None,
    )
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in info.name) or "table"
    return _download(ExportFile(f"{safe}.plan.toml", "application/toml", text.encode()))


def _count_rows(conn: Connection, table: str) -> int | None:
    try:
        with conn.engine.connect() as db:
            t = reflect(conn.engine, table)
            return db.execute(select(func.count()).select_from(t)).scalar_one()
    except SQLAlchemyError:
        return None


def _download(file: ExportFile):
    return send_file(
        io.BytesIO(file.content),
        mimetype=file.mimetype,
        as_attachment=True,
        download_name=file.filename,
    )


@bp.route("/export", methods=["GET", "POST"])
def export_page():
    conn = _require_connection()
    form = ExportForm()
    form.locale.choices = list(LOCALES.items())
    form.fmt.choices = format_choices()
    names = list_tables(conn.engine)
    selected = set(request.form.getlist("table")) if form.is_submitted() else set()
    rows: dict[str, str] = {n: request.form.get(f"rows-{n}", "100") for n in names}

    if form.validate_on_submit():
        requests_: list[TableRequest] = []
        try:
            quality = _quality_from_form(form, None)
            for name in names:
                if name in selected:
                    try:
                        count = int(rows[name])
                    except ValueError:
                        raise GenerationError(f"Rows for {name} must be a whole number.") from None
                    requests_.append(TableRequest(name, count, quality=quality))
            file = export_dataset(
                conn.engine,
                requests_,
                ExportFormat(form.fmt.data),
                seed=form.seed.data,
                locale=form.locale.data,
            )
            return _download(file)
        except GenerationError as exc:
            flash(str(exc), "error")
        except SQLAlchemyError as exc:
            flash(f"Could not read the database: {getattr(exc, 'orig', None) or exc}", "error")

    return render_template("export.html", form=form, tables=names, selected=selected, rows=rows)


@bp.route("/sandbox", methods=["GET", "POST"])
def sandbox():
    conn = _require_connection()
    form = SandboxForm()
    form.locale.choices = list(LOCALES.items())
    names = list_tables(conn.engine)
    selected = set(request.form.getlist("table")) if form.is_submitted() else set(names)

    if form.validate_on_submit():
        try:
            chosen = [n for n in names if n in selected]
            if not chosen:
                raise GenerationError("Choose at least one table.")
            result = create_sandbox(
                conn.engine,
                new_sqlite_url(form.path.data.strip()),
                tables=chosen,
                rows=form.rows.data,
                seed=form.seed.data,
                locale=form.locale.data,
            )
        except GenerationError as exc:
            flash(str(exc), "error")
        except SQLAlchemyError as exc:
            flash(f"Could not create the sandbox: {getattr(exc, 'orig', None) or exc}", "error")
        else:
            path = result.url.database
            flash(
                f"Sandbox ready at {path} with {len(result.tables)} table(s). "
                "Your database was only read.",
                "success",
            )
            if result.skipped:
                shown = "; ".join(result.skipped[:5])
                more = len(result.skipped) - 5
                flash(
                    f"Not copied: {shown}{f'; and {more} more' if more > 0 else ''}.",
                    "warning",
                )
            if form.switch.data:
                _close_current_connection()
                engine = make_engine(result.url)
                spec = ENGINES[EngineKind.SQLITE]
                new = _registry().add(engine, f"{spec.label} sandbox · {path}")
                session[SESSION_KEY] = new.id
                return redirect(url_for("web.tables"))
            return redirect(url_for("web.sandbox"))

    return render_template("sandbox.html", form=form, tables=names, selected=selected)


@bp.get("/streams")
def streams():
    conn = _require_connection()
    jobs = _streams().jobs(conn.id)
    return render_template("streams.html", jobs=jobs, action_form=EmptyForm())


@bp.get("/streams.json")
def streams_json():
    conn = _current_connection()
    jobs = _streams().jobs(conn.id) if conn else []
    return jsonify([j.as_dict() for j in jobs])


@bp.post("/streams/<job_id>/stop")
def stop_stream(job_id: str):
    conn = _require_connection()
    if EmptyForm().validate_on_submit() and not _streams().stop(job_id, connection_id=conn.id):
        abort(404)
    return redirect(url_for("web.streams"))


@bp.post("/streams/clear")
def clear_streams():
    conn = _require_connection()
    if EmptyForm().validate_on_submit():
        _streams().clear_finished(conn.id)
    return redirect(url_for("web.streams"))
