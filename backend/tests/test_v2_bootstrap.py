"""V2 wiring without Docker: configuration, secrets, factories, simulated stack.

From backend/:  python -m pytest tests/test_v2_bootstrap.py
"""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.infrastructure import create_admin
from app.infrastructure.bootstrap import (
    ConfigurationError,
    V2Settings,
    build_container,
    load_factory,
)
from app.infrastructure.simulated import InMemoryPersistence
from app.main import create_app
from tests.v2_support import fixture_body

SOURCE_KEY = "k" * 40


@pytest.mark.parametrize(
    "kwargs",
    [
        {"adapters": "simulated", "app_env": "production"},
        {"cookie_secure": False, "app_env": "production"},
        {"adapters": "sqlite"},
        {"source_id": ""},
    ],
)
def test_unsafe_settings_rejected(kwargs):
    with pytest.raises(ConfigurationError):
        V2Settings(**kwargs).validate()


def test_settings_defaults():
    s = V2Settings.from_environ({})
    assert (s.app_env, s.source_id, s.adapters, s.worker, s.cookie_secure) == (
        "production", "pam-demo", "postgres", True, True,
    )
    assert s.source_api_key_file == "/run/secrets/source_api_key"


@pytest.mark.parametrize(
    "name,value",
    [("TRUSTLOG_WORKER", "maybe"), ("TRUSTLOG_WORKER_POLL", "x"),
     ("TRUSTLOG_SESSION_TTL_MINUTES", "0")],
)
def test_invalid_values_rejected(name, value):
    with pytest.raises(ConfigurationError, match=name):
        V2Settings.from_environ({name: value})


def test_missing_adapter_factory_is_a_clear_error():
    with pytest.raises(ConfigurationError, match="factory not available"):
        load_factory("app.adapters.does_not_exist:build")
    with pytest.raises(ConfigurationError):
        load_factory("no-colon")


def _simulated_environ(tmp_path: Path, key: str = SOURCE_KEY) -> dict[str, str]:
    (tmp_path / "source_api_key").write_text(key + "\n", encoding="utf-8")
    (tmp_path / "admin_pw").write_text("local demo password\n", encoding="utf-8")
    return {
        "APP_ENV": "development",
        "TRUSTLOG_ADAPTERS": "simulated",
        "TRUSTLOG_SOURCE_API_KEY_FILE": str(tmp_path / "source_api_key"),
        "TRUSTLOG_COOKIE_SECURE": "false",
        "TRUSTLOG_WORKER_INTERVAL": "0.05",
        "TRUSTLOG_WORKER_POLL": "0.05",
        "TRUSTLOG_DEV_ADMIN": "demo-admin",
        "TRUSTLOG_DEV_ADMIN_PASSWORD_FILE": str(tmp_path / "admin_pw"),
    }


def test_short_source_key_rejected(tmp_path):
    with pytest.raises(ValueError, match="at least 32"):
        build_container(_simulated_environ(tmp_path, key="short"))


def test_source_key_must_be_a_single_line(tmp_path):
    environ = _simulated_environ(tmp_path)
    Path(environ["TRUSTLOG_SOURCE_API_KEY_FILE"]).write_bytes(b"a" * 40 + b"\n\n")
    with pytest.raises(ConfigurationError, match="single line"):
        build_container(environ)


def test_postgres_profile_needs_pg_variables(tmp_path):
    environ = _simulated_environ(tmp_path)
    environ.update(APP_ENV="production", TRUSTLOG_ADAPTERS="postgres",
                   TRUSTLOG_COOKIE_SECURE="true")
    with pytest.raises(ConfigurationError, match="PGHOST"):
        build_container(environ)


def test_simulated_stack_end_to_end(tmp_path):
    environ = _simulated_environ(tmp_path)
    app = create_app(app_env="development", container_factory=lambda: build_container(environ))
    headers = {"Authorization": "Bearer " + SOURCE_KEY}
    with TestClient(app) as client:  # the lifespan starts the worker thread
        assert client.post("/api/v2/submissions", json=fixture_body(),
                           headers=headers).status_code == 201
        deadline = time.time() + 5
        while time.time() < deadline:
            status = client.post("/api/v2/submissions", json=fixture_body(),
                                 headers=headers).json()
            if status["anchor_status"] == "confirmed":
                break
            time.sleep(0.05)
        assert status["anchor_status"] == "confirmed"
        assert client.get("/docs").status_code == 200
        loop = app.state.v2.worker_loop
        assert loop.running
    assert not loop.running  # stopped at shutdown


def test_create_admin_command(monkeypatch, capsys):
    db = InMemoryPersistence()
    monkeypatch.setattr(sys, "stdin", io.StringIO("a sufficiently long pw\n"))
    assert create_admin.main(["--login", "Demo-Admin", "--password-stdin"],
                             admin_store=db.admins) == 0
    admin = db.admins.by_login("demo-admin")
    assert admin.active and admin.password_hash.startswith("$argon2id$")
    assert "Account created: demo-admin" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("short\n"))
    assert create_admin.main(["--login", "x", "--password-stdin"], admin_store=db.admins) == 2


def test_create_admin_reports_missing_configuration(monkeypatch, capsys):
    for name in ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER"):
        monkeypatch.delenv(name, raising=False)
    pytest.importorskip("psycopg_pool")
    monkeypatch.setitem(sys.modules, "app.adapters.persistence.v2",
                        type(sys)("app.adapters.persistence.v2"))
    sys.modules["app.adapters.persistence.v2"].PostgresAdminStore = object
    assert create_admin.main(["--login", "demo-admin", "--password-stdin"]) == 2
    assert "missing environment variables" in capsys.readouterr().err
