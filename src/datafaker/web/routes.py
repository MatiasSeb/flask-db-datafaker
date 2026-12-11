"""HTTP routes: pick an engine, connect, browse tables and columns."""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    session,
    url_for,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from datafaker.db.engines import (
    DEFAULT_MSSQL_DRIVER,
    ENGINES,
    EngineKind,
    ServerCredentials,
    build_server_url,
    build_sqlite_url,
    make_engine,
)
from datafaker.db.introspect import describe_table, list_tables
from datafaker.db.registry import Connection, ConnectionRegistry
from datafaker.web.forms import EmptyForm, ServerConnectionForm, SQLiteConnectionForm

bp = Blueprint("web", __name__)

SESSION_KEY = "connection_id"


def _registry() -> ConnectionRegistry:
    return current_app.extensions["datafaker.connections"]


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
    return {"current_connection": _current_connection(), "disconnect_form": EmptyForm()}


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
        try:
            if is_sqlite:
                url = build_sqlite_url(form.path.data)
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
            engine = make_engine(url, current_app.config["CONNECT_TIMEOUT"])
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
            _registry().remove(session.get(SESSION_KEY))
            label = f"{spec.label} · {url.render_as_string(hide_password=True)}"
            conn = _registry().add(engine, label)
            session[SESSION_KEY] = conn.id
            flash("Connected.", "success")
            return redirect(url_for("web.tables"))

    return render_template("connect.html", spec=spec, form=form, is_sqlite=is_sqlite)


@bp.post("/disconnect")
def disconnect():
    form = EmptyForm()
    if form.validate_on_submit():
        _registry().remove(session.pop(SESSION_KEY, None))
        flash("Disconnected.", "success")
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


@bp.get("/tables/<path:name>")
def table_detail(name: str):
    conn = _require_connection()
    try:
        info = describe_table(conn.engine, name)
    except LookupError:
        abort(404)
    except SQLAlchemyError as exc:
        flash(f"Could not read table: {getattr(exc, 'orig', None) or exc}", "error")
        return redirect(url_for("web.tables"))
    return render_template("table.html", table=info)
