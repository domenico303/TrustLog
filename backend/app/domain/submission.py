"""Domain models for the V1 test acquisition.

The domain does not depend on FastAPI, Pydantic or PostgreSQL: adapters
translate their own formats into these objects and back.

Contract shared with feature/database:

* ``Event(event_id, timestamp, payload, metadata)``
* ``Submission(source_id, submission_id, events)``
* ``Receipt(source_id, submission_id, event_count)``

Rules:

* IDs are non-empty strings (whitespace-only is rejected);
* ``timestamp`` is a timezone-aware ``datetime`` (the HTTP adapter
  normalises it to UTC before building the event);
* ``payload`` and ``metadata`` are JSON objects, i.e. ``dict`` with string
  keys, checked at every nesting level: values are only objects, arrays,
  strings, finite numbers, booleans or ``null`` (``NaN`` and ``Infinity``
  are not JSON and PostgreSQL JSONB rejects them);
* IDs, keys and string values must be storable as PostgreSQL ``TEXT`` /
  ``JSONB`` and encodable as UTF-8: the NUL character and unpaired
  surrogates are rejected here, so the request fails before any write
  instead of failing inside the transaction;
* ``events`` is a non-empty sequence that keeps the received order; it is
  stored as a ``tuple`` so it cannot change after validation. The position of
  an event is its index, starting from 0.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

JsonObject = dict[str, Any]


def _require_storable_text(field_name: str, value: str) -> None:
    # PostgreSQL TEXT and JSONB cannot hold U+0000.
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain the NUL character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        # Lone surrogates (e.g. JSON "\ud800") are valid Python str but not
        # valid Unicode text: the driver could not send them.
        raise ValueError(f"{field_name} must be valid Unicode text") from None


def _require_id(field_name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    _require_storable_text(field_name, value)


@dataclass(frozen=True, slots=True)
class _LeaveContainer:
    """Marker pushed after a container's children (iterative DFS)."""

    container_id: int


def _require_json_object(field_name: str, value: object) -> None:
    """Check that ``value`` is a JSON object, at every nesting level.

    Iterative (no recursion limit on deep documents) and cycle-safe.
    """
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a JSON object")
    pending: list[object] = [value]
    ancestors: set[int] = set()  # containers on the current path
    while pending:
        node = pending.pop()
        if isinstance(node, _LeaveContainer):
            ancestors.discard(node.container_id)
            continue
        if isinstance(node, (Mapping, list, tuple)):
            # A container shared by two branches is fine; one that contains
            # itself cannot be serialised as JSON.
            if id(node) in ancestors:
                raise ValueError(f"{field_name} must not contain cycles")
            ancestors.add(id(node))
            pending.append(_LeaveContainer(id(node)))
        if isinstance(node, Mapping):
            for key, item in node.items():
                if not isinstance(key, str):
                    raise ValueError(f"{field_name} must only have string keys")
                _require_storable_text(field_name, key)
                pending.append(item)
        elif isinstance(node, (list, tuple)):
            pending.extend(node)
        elif isinstance(node, str):
            _require_storable_text(field_name, node)
        elif isinstance(node, float):
            if not math.isfinite(node):
                raise ValueError(f"{field_name} must not contain NaN or Infinity")
        elif node is None or isinstance(node, int):  # bool is a subclass of int
            continue
        else:
            raise ValueError(
                f"{field_name} contains a value that is not JSON: "
                f"{type(node).__name__}"
            )


@dataclass(frozen=True, slots=True)
class Event:
    """A single event of an administrative session."""

    event_id: str
    timestamp: datetime
    payload: JsonObject
    metadata: JsonObject

    def __post_init__(self) -> None:
        _require_id("event_id", self.event_id)
        if not isinstance(self.timestamp, datetime):
            raise ValueError("timestamp must be a datetime")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        _require_json_object("payload", self.payload)
        _require_json_object("metadata", self.metadata)


@dataclass(frozen=True, slots=True)
class Submission:
    """A source submission, identified by the pair (source_id, submission_id)."""

    source_id: str
    submission_id: str
    events: tuple[Event, ...]

    def __post_init__(self) -> None:
        _require_id("source_id", self.source_id)
        _require_id("submission_id", self.submission_id)
        if isinstance(self.events, (str, bytes, Mapping)) or not isinstance(
            self.events, Sequence
        ):
            raise ValueError("events must be a list of Event")
        # Copy into a tuple: the received order is preserved and the sequence
        # cannot be modified after validation.
        events = tuple(self.events)
        if not events:
            raise ValueError("events must not be empty")
        if not all(isinstance(event, Event) for event in events):
            raise ValueError("events must only contain Event instances")
        object.__setattr__(self, "events", events)

    @property
    def key(self) -> tuple[str, str]:
        """Submission key: (source_id, submission_id)."""
        return (self.source_id, self.submission_id)


@dataclass(frozen=True, slots=True)
class Receipt:
    """Confirmation returned after the submission has been committed."""

    source_id: str
    submission_id: str
    event_count: int

    def __post_init__(self) -> None:
        _require_id("source_id", self.source_id)
        _require_id("submission_id", self.submission_id)
        if (
            isinstance(self.event_count, bool)
            or not isinstance(self.event_count, int)
            or self.event_count < 1
        ):
            raise ValueError("event_count must be a positive integer")
