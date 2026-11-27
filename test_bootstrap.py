"""Tests for the configuration read by the composition root (no database).

From backend/:  python -m pytest tests/test_bootstrap.py
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.infrastructure.bootstrap import (
    ConfigurationError,
    pg_connection_kwargs,
    read_secret,
)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"s3cret\n", "s3cret"),
        (b"s3cret\r\n", "s3cret"),  # PostgreSQL also stores "s3cret" (initdb strips CR)
        (b"s3cret", "s3cret"),
        (b" with spaces \n", " with spaces "),
        ("pàss€\n".encode("utf-8"), "pàss€"),
        (b"a\tb\n", "a\tb"),
    ],
)
def test_read_secret_removes_only_final_newline(tmp_path: Path, content: bytes, expected: str) -> None:
    secret = tmp_path / "db_password.txt"
    secret.write_bytes(content)

    assert read_secret(secret) == expected


@pytest.mark.parametrize(
    "content",
    [
        b"two\n\n",  # PostgreSQL would store "two", the backend "two\n"
        b"ab\rcd\n",  # read_text would have turned the CR into LF
        b"first\nsecond\n",
        b"trailing-cr\r",
    ],
)
def test_read_secret_rejects_line_breaks_left_after_final_newline(
    tmp_path: Path, content: bytes
) -> None:
    secret = tmp_path / "db_password.txt"
    secret.write_bytes(content)

    with pytest.raises(ConfigurationError, match="single line"):
        read_secret(secret)


def test_read_secret_rejects_invalid_utf8(tmp_path: Path) -> None:
    secret = tmp_path / "db_password.txt"
    secret.write_bytes(b"\xff\xfe\n")

    with pytest.raises(ConfigurationError, match="UTF-8"):
        read_secret(secret)


@pytest.mark.parametrize("content", [b"", b"\n", b"\r\n"])
def test_read_secret_rejects_empty_secret(tmp_path: Path, content: bytes) -> None:
    secret = tmp_path / "db_password.txt"
    secret.write_bytes(content)

    with pytest.raises(ConfigurationError):
        read_secret(secret)


def test_read_secret_reports_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        read_secret(tmp_path / "missing.txt")


def _environ(tmp_path: Path, **overrides: str) -> dict[str, str]:
    secret = tmp_path / "db_password.txt"
    secret.write_text("local\n", encoding="utf-8")
    environ = {
        "PGHOST": "db",
        "PGPORT": "5432",
        "PGDATABASE": "trustlog",
        "PGUSER": "trustlog",
        "DB_PASSWORD_FILE": str(secret),
    }
    environ.update(overrides)
    return environ


def test_pg_connection_kwargs_uses_backend_service_variables(tmp_path: Path) -> None:
    assert pg_connection_kwargs(_environ(tmp_path)) == {
        "host": "db",
        "port": 5432,
        "dbname": "trustlog",
        "user": "trustlog",
        "password": "local",
    }


@pytest.mark.parametrize("missing", ["PGHOST", "PGPORT", "PGDATABASE", "PGUSER"])
def test_pg_connection_kwargs_requires_every_pg_variable(tmp_path: Path, missing: str) -> None:
    environ = _environ(tmp_path)
    del environ[missing]

    with pytest.raises(ConfigurationError, match=missing):
        pg_connection_kwargs(environ)


def test_pg_connection_kwargs_rejects_non_numeric_port(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        pg_connection_kwargs(_environ(tmp_path, PGPORT="five"))
