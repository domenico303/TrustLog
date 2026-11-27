"""Outbound port to submission persistence (contract for feature/database).

The PostgreSQL adapter (``PostgresAuditLogRepository``) implements this port.
The application core only knows this contract and the two exceptions declared
here: no driver error may reach the HTTP route.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.submission import Receipt, Submission


class DuplicateSubmission(Exception):
    """The pair (source_id, submission_id) is already stored.

    The repository rolls back the transaction before raising it: no row of
    the rejected submission remains in the database.
    """

    def __init__(self, source_id: str, submission_id: str) -> None:
        self.source_id = source_id
        self.submission_id = submission_id
        super().__init__(
            f"submission already registered: source_id={source_id!r}, "
            f"submission_id={submission_id!r}"
        )


class PersistenceError(Exception):
    """Any persistence error other than a duplicate.

    The repository rolls back the transaction before raising it. The original
    driver error can be chained with ``raise ... from exc``.
    """


class AuditLogRepositoryPort(ABC):
    """Atomic persistence of a submission.

    A submission is keyed by the pair ``(source_id, submission_id)``.
    """

    @abstractmethod
    def save(self, submission: Submission) -> Receipt:
        """Store the header and all events in a single transaction.

        Events are stored in the order of ``submission.events``, with
        positions starting from 0. The receipt is returned only after commit.

        Raises:
            DuplicateSubmission: if the submission key already exists.
            PersistenceError: for any other write failure.
        """
