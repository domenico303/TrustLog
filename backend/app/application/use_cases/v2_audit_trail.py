"""Trail of administrative operations: who, what, when, with which outcome.

Baseline 1 of the shared contract has no persistence port for this trail, so the
default implementation writes JSON lines to the ``trustlog.audit`` logger (container
stdout) and keeps the most recent entries in memory for the status page. A durable
table needs a new version of the shared contract.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Protocol


@dataclass(frozen=True)
class AuditEntry:
    at: datetime
    actor: str
    action: str
    target: str
    outcome: str
    detail: str = ""

    def as_json(self) -> str:
        data = asdict(self)
        at = self.at.astimezone(UTC).isoformat(timespec="microseconds")
        data["at"] = at.replace("+00:00", "Z")
        return json.dumps(data, sort_keys=True, ensure_ascii=False)


class AuditTrail(Protocol):
    def record(
        self, actor: str, action: str, target: str, outcome: str, detail: str = ""
    ) -> None: ...


class LoggingAuditTrail:
    """Write every entry as JSON to ``trustlog.audit`` and keep the latest in memory."""

    def __init__(
        self,
        logger: logging.Logger | None = None,
        keep: int = 200,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._logger = logger or logging.getLogger("trustlog.audit")
        self._keep = keep
        self._clock = clock
        self._lock = threading.Lock()
        self._recent: list[AuditEntry] = []

    def record(
        self, actor: str, action: str, target: str, outcome: str, detail: str = ""
    ) -> None:
        entry = AuditEntry(self._clock(), actor, action, target, outcome, detail)
        self._logger.info(entry.as_json())
        with self._lock:
            self._recent.append(entry)
            del self._recent[: -self._keep]

    def recent(self) -> tuple[AuditEntry, ...]:
        with self._lock:
            return tuple(reversed(self._recent))
