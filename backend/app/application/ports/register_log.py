"""Inbound port for registering a submission.

The HTTP adapter (``app.adapters.api.acquisition``) calls this port.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.submission import Receipt, Submission


class RegisterLogPort(ABC):
    @abstractmethod
    def register(self, submission: Submission) -> Receipt:
        """Register a submission and return its receipt.

        In V1 the receipt only confirms that the test submission was
        persisted (no encryption, block or anchoring yet).

        Raises:
            DuplicateSubmission: if the submission is already registered.
            PersistenceError: if the write did not succeed.
        """
