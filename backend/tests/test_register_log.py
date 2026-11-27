"""Tests for RegisterLogUseCase in isolation (in-memory repository).

From backend/:  python -m pytest tests/test_register_log.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.application.ports.audit_log_repository import (
    AuditLogRepositoryPort,
    DuplicateSubmission,
    PersistenceError,
)
from app.application.ports.register_log import RegisterLogPort
from app.application.use_cases.register_log import RegisterLogUseCase
from app.domain.submission import Event, Receipt, Submission


class InMemoryAuditLogRepository(AuditLogRepositoryPort):
    """Test repository: records calls and simulates the unique key."""

    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.saved: dict[tuple[str, str], list[Event]] = {}
        self.calls: list[Submission] = []
        self.returned: list[Receipt] = []
        self._fail_with = fail_with

    def save(self, submission: Submission) -> Receipt:
        self.calls.append(submission)
        if self._fail_with is not None:
            raise self._fail_with
        if submission.key in self.saved:
            raise DuplicateSubmission(submission.source_id, submission.submission_id)
        self.saved[submission.key] = list(submission.events)
        receipt = Receipt(
            source_id=submission.source_id,
            submission_id=submission.submission_id,
            event_count=len(submission.events),
        )
        self.returned.append(receipt)
        return receipt


def make_submission(submission_id: str = "invio-001") -> Submission:
    """Submission from the example on page 7 of the V1 guide."""
    return Submission(
        source_id="pam-demo",
        submission_id=submission_id,
        events=[
            Event(
                event_id="e1",
                timestamp=datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc),
                payload={"action": "login"},
                metadata={},
            ),
            Event(
                event_id="e2",
                timestamp=datetime(2026, 11, 30, 9, 1, tzinfo=timezone.utc),
                payload={"action": "logout"},
                metadata={},
            ),
        ],
    )


def test_use_case_implements_register_log_port() -> None:
    assert isinstance(RegisterLogUseCase(InMemoryAuditLogRepository()), RegisterLogPort)


def test_register_passes_events_in_order_and_returns_save_receipt() -> None:
    repository = InMemoryAuditLogRepository()
    use_case = RegisterLogUseCase(repository)
    submission = make_submission()

    receipt = use_case.register(submission)

    assert len(repository.calls) == 1
    assert repository.calls[0] is submission
    assert [event.event_id for event in repository.saved[("pam-demo", "invio-001")]] == [
        "e1",
        "e2",
    ]
    assert receipt is repository.returned[0]
    assert receipt == Receipt(
        source_id="pam-demo", submission_id="invio-001", event_count=2
    )


def test_register_preserves_received_order_even_if_not_chronological() -> None:
    base = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    ids = ["e3", "e1", "e2"]
    submission = Submission(
        source_id="pam-demo",
        submission_id="invio-ordine",
        events=[
            Event(event_id=event_id, timestamp=base - timedelta(minutes=i),
                  payload={"n": i}, metadata={})
            for i, event_id in enumerate(ids)
        ],
    )
    repository = InMemoryAuditLogRepository()

    RegisterLogUseCase(repository).register(submission)

    assert [e.event_id for e in repository.saved[submission.key]] == ids


def test_register_propagates_duplicate_submission() -> None:
    repository = InMemoryAuditLogRepository()
    use_case = RegisterLogUseCase(repository)
    use_case.register(make_submission())

    with pytest.raises(DuplicateSubmission) as excinfo:
        use_case.register(make_submission())

    assert (excinfo.value.source_id, excinfo.value.submission_id) == (
        "pam-demo",
        "invio-001",
    )
    assert len(repository.saved) == 1


def test_register_propagates_persistence_error() -> None:
    error = PersistenceError("connection lost")
    use_case = RegisterLogUseCase(InMemoryAuditLogRepository(fail_with=error))

    with pytest.raises(PersistenceError) as excinfo:
        use_case.register(make_submission())

    assert excinfo.value is error


# --- Domain model rules --------- -----------------------------------------

def _event(**overrides: object) -> Event:
    values: dict[str, object] = {
        "event_id": "e1",
        "timestamp": datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc),
        "payload": {"action": "login"},
        "metadata": {},
    }
    values.update(overrides)
    return Event(**values)  # type: ignore[arg-type]


def test_submission_rejects_empty_events() -> None:
    with pytest.raises(ValueError):
        Submission(source_id="pam-demo", submission_id="invio-001", events=[])


@pytest.mark.parametrize("field", ["source_id", "submission_id"])
@pytest.mark.parametrize("value", ["", "   ", None, 1])
def test_submission_rejects_invalid_ids(field: str, value: object) -> None:
    values: dict[str, object] = {
        "source_id": "pam-demo",
        "submission_id": "invio-001",
        "events": [_event()],
    }
    values[field] = value
    with pytest.raises(ValueError):
        Submission(**values)  # type: ignore[arg-type]


def test_submission_events_are_an_immutable_copy_in_received_order() -> None:
    events = [_event(event_id="e1"), _event(event_id="e2")]
    submission = Submission(source_id="pam-demo", submission_id="invio-001", events=events)
    events.append(_event(event_id="e3"))

    assert isinstance(submission.events, tuple)
    assert [e.event_id for e in submission.events] == ["e1", "e2"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_id": ""},
        {"timestamp": datetime(2026, 11, 30, 9, 0)},  # no timezone
        {"timestamp": "2026-11-30T09:00:00Z"},  # string, not datetime
        {"payload": ["login"]},
        {"payload": None},
        {"metadata": {1: "non-string key"}},
        # Not JSON: PostgreSQL JSONB would reject them inside the transaction.
        {"payload": {"x": float("nan")}},
        {"payload": {"x": float("inf")}},
        {"metadata": {"nested": [1, {"y": float("-inf")}]}},
        {"payload": {"nested": {2: "non-string key at depth 2"}}},
        {"payload": {"when": datetime(2026, 11, 30, tzinfo=timezone.utc)}},
        {"payload": {"raw": b"bytes"}},
        {"payload": {"set": {1, 2}}},
        # Not storable as PostgreSQL TEXT / JSONB or not encodable as UTF-8.
        {"payload": {"action": "log\x00in"}},
        {"payload": {"k\x00": "v"}},
        {"metadata": {"note": "\ud800"}},
        {"event_id": "e\x001"},
        {"event_id": "\udfff"},
    ],
)
def test_event_rejects_invalid_values(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _event(**overrides)


def test_event_accepts_any_valid_json_object() -> None:
    shared = {"ok": True}
    payload = {
        "action": "login",
        "user": "mària",
        "emoji": "🔐",
        "count": 3,
        "big": 10**30,
        "ratio": -0.5,
        "flags": [True, False, None],
        "nested": {"list": [{"a": 1}, [], {}]},
        "a": shared,
        "b": shared,  # shared sub-object, not a cycle
    }

    assert _event(payload=payload).payload == payload


def test_event_rejects_cyclic_payload() -> None:
    payload: dict[str, object] = {}
    payload["self"] = payload

    with pytest.raises(ValueError, match="cycles"):
        _event(payload=payload)


def test_event_validates_deeply_nested_payload_without_recursion_error() -> None:
    payload: dict[str, object] = {}
    node = payload
    for _ in range(5000):
        child: dict[str, object] = {}
        node["n"] = child
        node = child
    node["bad"] = float("nan")

    with pytest.raises(ValueError, match="NaN"):
        _event(payload=payload)


@pytest.mark.parametrize("field", ["source_id", "submission_id"])
@pytest.mark.parametrize("value", ["pam\x00demo", "\ud800"])
def test_submission_rejects_ids_not_storable_as_text(field: str, value: str) -> None:
    values: dict[str, object] = {
        "source_id": "pam-demo",
        "submission_id": "invio-001",
        "events": [_event()],
    }
    values[field] = value
    with pytest.raises(ValueError):
        Submission(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize("count", [0, -1, True, 1.0])
def test_receipt_rejects_invalid_event_count(count: object) -> None:
    with pytest.raises(ValueError):
        Receipt(source_id="pam-demo", submission_id="invio-001", event_count=count)  # type: ignore[arg-type]
