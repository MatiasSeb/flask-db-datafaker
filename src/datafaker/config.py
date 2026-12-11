"""Application settings, read from environment variables with safe defaults."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    """Runtime settings for the Flask app.

    A random SECRET_KEY is generated per process when DATAFAKER_SECRET_KEY is not set.
    That is fine for a local tool: sessions only need to survive while the server runs.
    """

    SECRET_KEY: str = field(
        default_factory=lambda: os.environ.get("DATAFAKER_SECRET_KEY") or secrets.token_hex(32)
    )
    DEBUG: bool = field(default_factory=lambda: _env_bool("DATAFAKER_DEBUG"))
    TESTING: bool = False
    # Seconds to wait when opening a connection to a remote database.
    CONNECT_TIMEOUT: int = field(
        default_factory=lambda: int(os.environ.get("DATAFAKER_CONNECT_TIMEOUT", "5"))
    )
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    WTF_CSRF_TIME_LIMIT: int | None = None

    def as_mapping(self) -> dict[str, object]:
        return dict(self.__dict__)
