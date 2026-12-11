"""Flask application factory."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import Flask
from flask_wtf.csrf import CSRFProtect

from datafaker.config import Settings
from datafaker.db.registry import ConnectionRegistry
from datafaker.generate.stream import StreamManager

csrf = CSRFProtect()


def create_app(overrides: Mapping[str, Any] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(Settings().as_mapping())
    if overrides:
        app.config.from_mapping(overrides)

    csrf.init_app(app)
    app.extensions["datafaker.connections"] = ConnectionRegistry()
    app.extensions["datafaker.streams"] = StreamManager()

    from datafaker.web.routes import bp

    app.register_blueprint(bp)
    return app
