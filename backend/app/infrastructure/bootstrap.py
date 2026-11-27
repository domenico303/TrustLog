"""Composition root: creates the PostgreSQL pool and wires adapters to use cases.

Environment of the ``backend`` service (compose.yaml):

* ``PGHOST``, ``PGPORT``, ``PGDATABASE``, ``PGUSER``: required;
* the password is read from the Docker secret ``/run/secrets/db_password``;
  the path can be overridden with ``DB_PASSWORD_FILE`` (useful outside
  Docker).

psycopg and the feature/database adapter are imported only inside
``build_container``: the rest of the backend and the use-case tests do not
need the driver installed.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.application.ports.register_log import RegisterLogPort
from app.application.use_cases.register_log import RegisterLogUseCase

DEFAULT_PASSWORD_FILE = "/run/secrets/db_password"
REQUIRED_PG_VARIABLES = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER")
POOL_OPEN_TIMEOUT_SECONDS = 30.0


class ConfigurationError(RuntimeError):
    """Missing or invalid configuration at backend startup."""


@dataclass(frozen=True)
class Container:
    """Objects built at startup plus the function that releases resources."""

    register_log: RegisterLogPort
    close: Callable[[], None]


def read_secret(path: str | os.PathLike[str]) -> str:
    """Read a secret, removing only the final line ending (LF or CRLF).

    Spaces and any other characters are kept: they are part of the password.

    The file is read as bytes: ``Path.read_text`` applies universal newlines
    and would silently turn a ``\\r`` inside the password into ``\\n``.

    The PostgreSQL image sets the password from the same file in two steps:
    ``$(< file)`` strips every trailing LF, then ``initdb --pwfile`` reads
    only the first line and strips its trailing CR/LF characters. So a final
    LF or CRLF gives the same password on both sides. A line break left
    after removing the final one (e.g. ``pw\\n\\n`` or ``a\\nb``) is
    rejected: there the two passwords would differ and the backend would
    fail with an authentication error that is hard to trace back to the
    file.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ConfigurationError(f"cannot read secret {path}: {exc}") from exc
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigurationError(f"secret {path} is not valid UTF-8") from exc
    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    if not value:
        raise ConfigurationError(f"secret {path} is empty")
    if "\n" in value or "\r" in value:
        raise ConfigurationError(
            f"secret {path} must be a single line (only one final line ending is allowed)"
        )
    return value


def pg_connection_kwargs(environ: Mapping[str, str]) -> dict[str, Any]:
    """Connection parameters from the PG variables and the password secret."""
    missing = [name for name in REQUIRED_PG_VARIABLES if not environ.get(name)]
    if missing:
        raise ConfigurationError(
            "missing environment variables: " + ", ".join(missing)
        )
    try:
        port = int(environ["PGPORT"])
    except ValueError as exc:
        raise ConfigurationError(f"invalid PGPORT: {environ['PGPORT']!r}") from exc
    return {
        "host": environ["PGHOST"],
        "port": port,
        "dbname": environ["PGDATABASE"],
        "user": environ["PGUSER"],
        "password": read_secret(environ.get("DB_PASSWORD_FILE", DEFAULT_PASSWORD_FILE)),
    }


def open_pool(connection_kwargs: Mapping[str, Any]):
    """Open a ``psycopg_pool.ConnectionPool`` and wait for the first connection."""
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        kwargs=dict(connection_kwargs),
        min_size=1,
        max_size=4,
        name="trustlog",
        open=False,
    )
    pool.open(wait=True, timeout=POOL_OPEN_TIMEOUT_SECONDS)
    return pool


def build_container(environ: Mapping[str, str] | None = None) -> Container:
    """Pool -> PostgresAuditLogRepository -> RegisterLogUseCase."""
    environ = os.environ if environ is None else environ
    pool = open_pool(pg_connection_kwargs(environ))
    try:
        # Adapter delivered by feature/database.
        from app.adapters.persistence.postgres_audit_log_repository import (
            PostgresAuditLogRepository,
        )

        repository = PostgresAuditLogRepository(pool)
    except BaseException:
        pool.close()
        raise
    return Container(register_log=RegisterLogUseCase(repository), close=pool.close)
