import sqlite3

import pytest

from datafaker import create_app


@pytest.fixture
def app():
    return create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "SECRET_KEY": "test"})


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sqlite_db(tmp_path):
    path = tmp_path / "sample.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE machines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(80) NOT NULL UNIQUE,
            installed_at DATETIME
        );
        CREATE TABLE readings (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machines(id),
            temperature REAL,
            rpm INTEGER DEFAULT 0
        );
        """
    )
    con.close()
    return path
