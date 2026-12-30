"""V2 acquisition (RegisterLog V2): idempotency before the gate, one submission -> one block.

Sequence agreed with feature/database (contract, page 15 of the V2 guide)::

    with store.acquisition() as tx:          # lock on the state row
        tx.find(source_id, submission_id)    # before the gate
        tx.reserve_next()                    # checks the gate, block ID + predecessor
        evidence.seal(...) / close_block(...)
        tx.insert(bundle)                    # events, block, pending anchor job
    # leaving the ``with`` commits; the receipt is returned only after that

A known submission is answered read-only, even while the gate is closed: the stored
events are decrypted by the evidence service and compared with the received ones in
canonical form. Ciphertexts are never compared (nonces differ on every seal).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.application.ports.v2 import BlockStore, EvidenceService
from app.domain.v2 import BlockBundle, EncryptedEvent, EventV2, GateClosed, ReceiptV2, StoredSubmission, SubmissionV2

__all__ = [
    "AcquisitionOutcome",
    "CloseBlockUseCase",
    "GateClosed",
    "SubmissionConflict",
    "SubmitSubmissionV2",
    "canonical_event",
    "normalize_submission",
]


class SubmissionConflict(Exception):
    """Same (source_id, submission_id) with different content: HTTP 409."""


@dataclass(frozen=True)
class AcquisitionOutcome:
    kind: Literal["created", "replayed"]
    receipt: ReceiptV2

    @property
    def created(self) -> bool:
        return self.kind == "created"


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _utc(ts: datetime) -> datetime:
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return ts.astimezone(UTC)


def canonical_event(event: EventV2) -> tuple[str, str, str, str, str, str]:
    """Comparable form of an event: IDs, UTC timestamp (microseconds), payload, metadata."""
    return (
        event.event_id,
        _utc(event.timestamp).isoformat(timespec="microseconds"),
        event.admin_id,
        event.action_type,
        _canonical_json(event.payload),
        _canonical_json(event.metadata),
    )


def normalize_submission(submission: SubmissionV2) -> SubmissionV2:
    """Timestamps in UTC before sealing: the same instant always gives the same bytes."""
    events = tuple(
        EventV2(e.event_id, _utc(e.timestamp), e.admin_id, e.action_type, e.payload, e.metadata)
        for e in submission.events
    )
    return SubmissionV2(submission.source_id, submission.submission_id, events)


class CloseBlockUseCase:
    """Close the accepted records inside the acquisition transaction."""

    def __init__(self, evidence: EvidenceService, clock: Callable[[], datetime]):
        self._evidence = evidence
        self._clock = clock

    def execute(self, block_id: int, prev_hash: bytes, records: tuple[EncryptedEvent, ...]) -> BlockBundle:
        return self._evidence.close_block(block_id, prev_hash, records, self._clock())


class SubmitSubmissionV2:
    """Synchronous V2 acquisition use case."""

    def __init__(
        self,
        store: BlockStore,
        evidence: EvidenceService,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._evidence = evidence
        self._close = CloseBlockUseCase(evidence, clock)

    def submit(self, submission: SubmissionV2) -> AcquisitionOutcome:
        """Return the outcome only after the transaction has committed.

        Raises ``SubmissionConflict`` (409) or ``GateClosed`` (503); any other
        exception goes through the context manager, which rolls back.
        """
        if not submission.events:
            raise ValueError("submission must contain at least one event")
        submission = normalize_submission(submission)
        outcome: AcquisitionOutcome | None = None
        with self._store.acquisition() as tx:
            existing = tx.find(submission.source_id, submission.submission_id)
            if existing is not None:
                self._ensure_same_content(existing, submission)
                outcome = AcquisitionOutcome("replayed", existing.receipt)
            else:
                block_id, prev_hash = tx.reserve_next()  # GateClosed when suspended
                records = tuple(
                    self._evidence.seal(
                        event, submission.source_id, submission.submission_id, position
                    )
                    for position, event in enumerate(submission.events)
                )
                bundle = self._close.execute(block_id, prev_hash, records)
                outcome = AcquisitionOutcome("created", tx.insert(bundle))
        # The commit succeeded: only now may the receipt leave towards the client.
        if outcome is None:  # pragma: no cover - the context manager swallowed an error
            raise RuntimeError("acquisition finished without an outcome")
        return outcome

    def _ensure_same_content(self, existing: StoredSubmission, incoming: SubmissionV2) -> None:
        records = sorted(existing.bundle.records, key=lambda r: r.position)
        if len(records) != len(incoming.events):
            raise SubmissionConflict("different number of events")
        for record, event in zip(records, incoming.events, strict=True):
            stored = self._evidence.open_event(record)
            if canonical_event(stored) != canonical_event(event):
                raise SubmissionConflict(f"different event at position {record.position}")
