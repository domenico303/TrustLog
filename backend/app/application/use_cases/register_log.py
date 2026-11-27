"""Use case that registers a submission (V1: test persistence only)."""

from __future__ import annotations

from app.application.ports.audit_log_repository import AuditLogRepositoryPort
from app.application.ports.register_log import RegisterLogPort
from app.domain.submission import Receipt, Submission


class RegisterLogUseCase(RegisterLogPort):
    """Receives the repository in its constructor (dependency injection).

    ``register`` delegates to ``save`` and returns the receipt it gets back.
    ``DuplicateSubmission`` and ``PersistenceError`` propagate unchanged:
    translating them to HTTP is the adapter's job.

    V2 will add here the idempotency check for identical retransmissions,
    the acquisition gate, encryption and per-event digests.
    """

    def __init__(self, repository: AuditLogRepositoryPort) -> None:
        self._repository = repository

    def register(self, submission: Submission) -> Receipt:
        return self._repository.save(submission)
