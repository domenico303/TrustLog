"""Tests for the HTTP adapter POST /test/submissions with a fake port.

No PostgreSQL needed. Requires fastapi and httpx (requirements-dev.txt).
From backend/:  python -m pytest tests/test_acquisition_api.py
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.adapters.api.acquisition import get_register_log  # noqa: E402
from app.application.ports.audit_log_repository import (  # noqa: E402
    DuplicateSubmission,
    PersistenceError,
)
from app.application.ports.register_log import RegisterLogPort  # noqa: E402
from app.domain.submission import Receipt, Submission  # noqa: E402
from app.infrastructure.bootstrap import Container  # noqa: E402
from app.main import create_app  # noqa: E402

VALID_BODY = {
    "source_id": "pam-demo",
    "submission_id": "invio-001",
    "events": [
        {"event_id": "e1", "timestamp": "2026-11-30T09:00:00Z",
         "payload": {"action": "login"}, "metadata": {}},
        {"event_id": "e2", "timestamp": "2026-11-30T09:01:00Z",
         "payload": {"action": "logout"}, "metadata": {}},
    ],
}


class FakeRegisterLog(RegisterLogPort):
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[Submission] = []
        self._error = error

    def register(self, submission: Submission) -> Receipt:
        self.calls.append(submission)
        if self._error is not None:
            raise self._error
        return Receipt(
            source_id=submission.source_id,
            submission_id=submission.submission_id,
            event_count=len(submission.events),
        )


def _no_database() -> Container:
    raise AssertionError("HTTP tests must not open the pool")


def make_client(port: RegisterLogPort, app_env: str = "development") -> TestClient:
    app = create_app(app_env=app_env, container_factory=_no_database)
    app.dependency_overrides[get_register_log] = lambda: port
    # Without "with" the lifespan (and therefore the pool) is not started.
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def port() -> FakeRegisterLog:
    return FakeRegisterLog()


@pytest.fixture
def client(port: FakeRegisterLog) -> Iterator[TestClient]:
    yield make_client(port)


def body(**changes: object) -> dict:
    data = copy.deepcopy(VALID_BODY)
    data.update(changes)
    return data


def test_valid_submission_returns_201_and_receipt(client, port) -> None:
    response = client.post("/test/submissions", json=VALID_BODY)

    assert response.status_code == 201
    assert response.json() == {
        "source_id": "pam-demo",
        "submission_id": "invio-001",
        "event_count": 2,
    }
    assert len(port.calls) == 1
    submission = port.calls[0]
    assert [e.event_id for e in submission.events] == ["e1", "e2"]
    assert submission.events[0].timestamp == datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    assert submission.events[0].payload == {"action": "login"}


def test_timestamps_are_normalized_to_utc(client, port) -> None:
    data = body()
    data["events"][0]["timestamp"] = "2026-11-30T10:00:00+01:00"

    response = client.post("/test/submissions", json=data)

    assert response.status_code == 201
    ts = port.calls[0].events[0].timestamp
    assert ts == datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    assert ts.utcoffset().total_seconds() == 0
    assert ts.tzinfo is timezone.utc


def test_missing_timestamp_of_second_event_returns_422_without_writes(client, port) -> None:
    # Negative check on page 7: invio-002 without the second event's timestamp.
    data = body(submission_id="invio-002")
    del data["events"][1]["timestamp"]

    response = client.post("/test/submissions", json=data)

    assert response.status_code == 422
    assert port.calls == []


def _without(field: str) -> dict:
    data = body()
    del data[field]
    return data


def _event_without(field: str) -> dict:
    data = body()
    del data["events"][0][field]
    return data


def _event_with(field: str, value: object) -> dict:
    data = body()
    data["events"][0][field] = value
    return data


@pytest.mark.parametrize(
    "data",
    [
        _without("source_id"),
        _without("submission_id"),
        _without("events"),
        _event_without("event_id"),
        _event_without("timestamp"),
        _event_without("payload"),
        _event_without("metadata"),
        body(source_id=""),
        body(submission_id="   "),
        body(source_id=123),
        body(events=[]),
        body(events="not a list"),
        body(extra="unknown field"),
        _event_with("event_id", ""),
        _event_with("event_id", 1),
        _event_with("timestamp", "2026-11-30T09:00:00"),  # no timezone
        _event_with("timestamp", "2026-11-30"),
        _event_with("timestamp", "30/11/2026 09:00"),
        _event_with("timestamp", "2026-13-30T09:00:00Z"),  # month 13
        _event_with("timestamp", 1795942800),  # numeric epoch
        _event_with("timestamp", None),
        # Valid ISO 8601, but the UTC instant is outside datetime's range.
        _event_with("timestamp", "0001-01-01T00:00:00+01:00"),
        _event_with("timestamp", "9999-12-31T23:59:59-01:00"),
        _event_with("timestamp", "٢٠٢٦-11-30T09:00:00Z"),  # non-ASCII digits
        _event_with("timestamp", "2026-11-30T09:00:00.123456789Z"),  # nanoseconds
        # Characters PostgreSQL TEXT / JSONB cannot store.
        body(source_id="pam\x00demo"),
        _event_with("event_id", "e\x001"),
        _event_with("payload", {"action": "log\x00in"}),
        _event_with("payload", ["login"]),
        _event_with("payload", None),
        _event_with("metadata", "x"),
        _event_with("unexpected", True),
    ],
)
def test_invalid_requests_return_422_before_any_write(client, port, data) -> None:
    response = client.post("/test/submissions", json=data)

    assert response.status_code == 422, response.text
    assert port.calls == []


def test_malformed_json_returns_422(client, port) -> None:
    response = client.post(
        "/test/submissions",
        content=b'{"source_id": "pam-demo",',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert port.calls == []


_RAW_EVENT_PREFIX = (
    '{"source_id": "pam-demo", "submission_id": "invio-001", "events": ['
    '{"event_id": "e1", "timestamp": "2026-11-30T09:00:00Z", "metadata": {}, '
)


@pytest.mark.parametrize(
    "payload",
    [
        '{"x": NaN}',
        '{"x": Infinity}',
        '{"x": [1, -Infinity]}',
        '{"x": 1e400}',  # overflows to inf
        '{"x": "\\ud800"}',  # lone surrogate
    ],
)
def test_payload_that_is_not_strict_json_returns_422(client, port, payload: str) -> None:
    # Python's json module accepts these tokens; PostgreSQL JSONB does not.
    # They must be rejected here, not inside the transaction (500).
    raw = _RAW_EVENT_PREFIX + '"payload": ' + payload + "}]}"

    response = client.post(
        "/test/submissions",
        content=raw.encode("ascii"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422, response.text
    assert port.calls == []


@pytest.mark.parametrize(
    "raw",
    [
        # Missing timestamp AND a NaN in the payload: the default handler
        # would echo the NaN and fail to render the 422.
        '{"source_id": "pam-demo", "submission_id": "invio-002", "events": ['
        '{"event_id": "e1", "payload": {"x": NaN}, "metadata": {}}]}',
        # Unknown key containing a lone surrogate ends up in "loc".
        '{"source_id": "pam-demo", "submission_id": "invio-002", "\\ud800": 1, '
        '"events": [{"event_id": "e1", "timestamp": "2026-11-30T09:00:00Z", '
        '"payload": {}, "metadata": {}}]}',
    ],
)
def test_validation_error_response_is_always_renderable(client, port, raw: str) -> None:
    response = client.post(
        "/test/submissions",
        content=raw.encode("ascii"),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422, response.text
    assert port.calls == []
    for error in response.json()["detail"]:
        assert set(error) == {"type", "loc", "msg"}


def test_validation_error_response_does_not_echo_the_payload(client, port) -> None:
    data = body(submission_id="invio-002")
    data["events"][1]["payload"] = {"secret": "do-not-echo"}
    del data["events"][1]["timestamp"]

    response = client.post("/test/submissions", json=data)

    assert response.status_code == 422
    assert "do-not-echo" not in response.text
    locs = [error["loc"] for error in response.json()["detail"]]
    assert ["body", "events", 1, "timestamp"] in locs


def test_duplicate_submission_returns_409_without_receipt() -> None:
    port = FakeRegisterLog(error=DuplicateSubmission("pam-demo", "invio-001"))
    response = make_client(port).post("/test/submissions", json=VALID_BODY)

    assert response.status_code == 409
    assert "event_count" not in response.json()


def test_persistence_error_returns_500_without_receipt_or_internal_details() -> None:
    port = FakeRegisterLog(error=PersistenceError("relation \"events\" does not exist"))
    response = make_client(port).post("/test/submissions", json=VALID_BODY)

    assert response.status_code == 500
    assert "event_count" not in response.json()
    assert "relation" not in response.text


@pytest.mark.parametrize("app_env", ["production", "test", "", "Development"])
def test_route_is_not_exposed_outside_development(port, app_env) -> None:
    client = make_client(port, app_env=app_env)

    response = client.post("/test/submissions", json=VALID_BODY)

    assert response.status_code == 404
    assert port.calls == []


def test_lifespan_wires_container_and_closes_it() -> None:
    port = FakeRegisterLog()
    closed: list[bool] = []
    app = create_app(
        app_env="development",
        container_factory=lambda: Container(register_log=port, close=lambda: closed.append(True)),
    )

    with TestClient(app) as client:
        response = client.post("/test/submissions", json=VALID_BODY)
        assert response.status_code == 201
        assert len(port.calls) == 1

    assert closed == [True]
