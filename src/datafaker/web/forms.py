"""WTForms definitions for the connection wizard."""

from __future__ import annotations

from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from wtforms import (
    BooleanField,
    FloatField,
    HiddenField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    SubmitField,
)
from wtforms.validators import DataRequired, Length, NumberRange, Optional, Regexp

# Hostname (RFC 1123 labels), IPv4 or bracket-less IPv6. Docker service names like "db" pass.
_LABEL = r"[A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
HOST_PATTERN = rf"^{_LABEL}(\.{_LABEL})*$|^[0-9a-fA-F:]+$"


class ServerConnectionForm(FlaskForm):
    host = StringField(
        "Host",
        default="localhost",
        validators=[
            DataRequired(),
            Length(max=253),
            Regexp(HOST_PATTERN, message="Enter a hostname or IP address."),
        ],
    )
    port = IntegerField("Port", validators=[Optional(), NumberRange(min=1, max=65535)])
    username = StringField("Username", validators=[DataRequired(), Length(max=128)])
    password = PasswordField("Password", validators=[Optional(), Length(max=512)])
    database = StringField("Database", validators=[DataRequired(), Length(max=128)])
    odbc_driver = StringField("ODBC driver", validators=[Optional(), Length(max=128)])
    trust_server_certificate = BooleanField("Trust server certificate", default=True)
    read_only = BooleanField(
        "Read-only: only export datasets, never write to this database",
        description="Use a database user with read-only grants for full safety.",
    )
    submit = SubmitField("Connect")


class SQLiteConnectionForm(FlaskForm):
    path = StringField(
        "Path to the SQLite file",
        validators=[DataRequired(), Length(max=4096)],
        description="Absolute path, or relative to the folder where datafaker was started.",
    )
    read_only = BooleanField("Read-only: only export datasets, never write to this file")
    submit = SubmitField("Open")


class EmptyForm(FlaskForm):
    """CSRF-only form for plain POST buttons."""

    submit = SubmitField("Submit")


def _pct(label: str, description: str) -> FloatField:
    return FloatField(
        label,
        validators=[Optional(), NumberRange(min=0, max=100)],
        description=description,
    )


class QualityFields:
    """Table wide data quality problems, in percent (see datafaker.generate.quality)."""

    duplicate_pct = _pct("% duplicate rows", "Rows that repeat an earlier row.")
    null_pct = _pct("% nulls", "Empty values, in every column but the primary key.")
    out_of_range_pct = _pct("% out of range", "Beyond min and max, or dates in the future.")
    invalid_pct = _pct("% invalid format", "' text ', N/A, wrong case, 12,5 or 31/12/2026.")

    def quality_rates(self) -> dict[str, float | None]:
        return {
            key: getattr(self, key).data
            for key in ("duplicate_pct", "null_pct", "out_of_range_pct", "invalid_pct")
        }


class GenerateForm(QualityFields, FlaskForm):
    rows = IntegerField(
        "Rows", default=100, validators=[DataRequired(), NumberRange(min=1, max=1_000_000)]
    )
    seed = IntegerField(
        "Seed",
        validators=[Optional(), NumberRange(min=0, max=2**32 - 1)],
        description="Same seed, same data. Leave empty for random.",
    )
    locale = SelectField("Language of fake data", default="en_US")
    tick_rows = IntegerField(
        "Rows per tick", default=1, validators=[Optional(), NumberRange(min=1, max=10_000)]
    )
    interval = FloatField(
        "Every (seconds)",
        default=1,
        validators=[Optional(), NumberRange(min=0.1, max=86_400)],
    )
    stream_to = StringField(
        "Send to",
        validators=[Optional(), Length(max=2048)],
        description="Empty: insert into this table. Or publish each row as JSON to "
        "kafka://localhost:9092/telemetry or mqtt://localhost:1883/plant/{machine_id}.",
    )
    fmt = SelectField("Format", default="csv")
    preview = SubmitField("Preview")
    insert = SubmitField("Insert rows")
    stream = SubmitField("Start streaming")
    export = SubmitField("Download")
    plan_file = FileField(
        "Plan file (.toml)",
        description="Columns the file leaves out get their suggested setting.",
    )
    download_plan = SubmitField("Download plan")
    load_plan = SubmitField("Load plan")
    # Per column data quality settings of a loaded plan file (JSON), kept across previews.
    quality_columns = HiddenField()


class ExportForm(QualityFields, FlaskForm):
    seed = IntegerField(
        "Seed",
        validators=[Optional(), NumberRange(min=0, max=2**32 - 1)],
        description="Same seed, same data. Leave empty for random.",
    )
    locale = SelectField("Language of fake data", default="en_US")
    fmt = SelectField("Format", default="csv")
    submit = SubmitField("Download dataset")


class SandboxForm(FlaskForm):
    path = StringField(
        "New SQLite file",
        default="datafaker-sandbox.sqlite",
        validators=[DataRequired(), Length(max=4096)],
        description="Relative paths are created in the folder where datafaker was started. "
        "For a PostgreSQL or MySQL sandbox, use `datafaker sandbox --to URL`.",
    )
    rows = IntegerField(
        "Rows per table", default=100, validators=[DataRequired(), NumberRange(min=1, max=100_000)]
    )
    seed = IntegerField("Seed", validators=[Optional(), NumberRange(min=0, max=2**32 - 1)])
    locale = SelectField("Language of fake data", default="en_US")
    switch = BooleanField("Switch to the sandbox when it is ready", default=True)
    submit = SubmitField("Create sandbox")
