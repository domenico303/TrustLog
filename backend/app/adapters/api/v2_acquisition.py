"""Inbound HTTP adapter ``POST /api/v2/submissions``: authenticated source, idempotency.

Order of the checks (nothing is written on any rejection):

1. ``Authorization: Bearer <token>`` compared in constant time        -> 401
2. body size                                                          -> 413
3. syntactically valid JSON (no NaN/Infinity, valid UTF-8)            -> 422
4. ``source_id`` consistent with the authenticated identity           -> 403
5. schema, order and fields of the events                             -> 422
6. use case: 201 new, 200 identical replay, 409 conflict,
   503 + ``Retry-After: 30`` for a new submission while suspended

The body is read by hand instead of being declared as a Pydantic parameter, so that
authentication happens before any parsing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

from app.adapters.api.v2_context import SourceCredential, get_v2
from app.application.use_cases.v2_acquisition import SubmissionConflict
from app.domain.v2 import EventV2, GateClosed, ReceiptV2, SubmissionV2

log = logging.getLogger("trustlog.api")

MAX_BODY_BYTES = 1_048_576
MAX_EVENTS = 1000
RETRY_AFTER_SECONDS = 30

# Same timestamp rule as the V1 adapter: ISO 8601 with mandatory offset, at most
# microseconds (the precision of the V2 evidence format).
_ISO_8601_WITH_OFFSET = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", re.ASCII
)


def source_matches(credential: SourceCredential, authorization: str | None) -> bool:
    if not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    # Fixed-length digests: compare_digest does not even reveal the length.
    given = hashlib.sha256(token.strip().encode("utf-8", "surrogatepass")).digest()
    expected = hashlib.sha256(credential.api_key.encode("utf-8")).digest()
    return hmac.compare_digest(given, expected)


def _storable(value: str) -> str:
    # PostgreSQL TEXT/JSONB cannot hold U+0000; lone surrogates are not valid UTF-8.
    if "\x00" in value:
        raise ValueError("the NUL character is not allowed")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("value must be valid Unicode text") from None
    return value


def _identifier(value: str) -> str:
    if value != value.strip():
        raise ValueError("leading or trailing whitespace is not allowed")
    return _storable(value)


def _utc_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _ISO_8601_WITH_OFFSET.fullmatch(value):
        raise ValueError("timestamp must be ISO 8601 with a timezone, e.g. 2026-11-30T09:00:00Z")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError):
        raise ValueError("timestamp is out of range") from None


def _json_text(value: JsonValue) -> JsonValue:
    pending: list[object] = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, item in node.items():
                _storable(key)
                pending.append(item)
        elif isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, str):
            _storable(node)
    return value


type Ident = Annotated[
    str, Field(min_length=1, max_length=128), AfterValidator(_identifier)
]
type UtcTimestamp = Annotated[datetime, BeforeValidator(_utc_timestamp)]
type JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_json_text)]


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event_id: Ident
    timestamp: UtcTimestamp
    admin_id: Ident
    action_type: Ident
    payload: JsonObject
    metadata: JsonObject


class SubmissionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: Ident
    submission_id: Ident
    events: Annotated[list[EventIn], Field(min_length=1, max_length=MAX_EVENTS)]

    @model_validator(mode="after")
    def _order(self) -> SubmissionIn:
        seen: set[str] = set()
        previous: datetime | None = None
        for index, event in enumerate(self.events):
            if event.event_id in seen:
                raise ValueError(f"duplicate event_id at position {index}")
            seen.add(event.event_id)
            if previous is not None and event.timestamp < previous:
                raise ValueError(f"timestamp out of order at position {index}")
            previous = event.timestamp
        return self

    def to_domain(self) -> SubmissionV2:
        return SubmissionV2(
            self.source_id,
            self.submission_id,
            tuple(
                EventV2(e.event_id, e.timestamp, e.admin_id, e.action_type, e.payload, e.metadata)
                for e in self.events
            ),
        )


def receipt_json(receipt: ReceiptV2) -> dict:
    return {
        "source_id": receipt.source_id,
        "submission_id": receipt.submission_id,
        "event_count": receipt.event_count,
        "block_id": receipt.block_id,
        "anchor_status": receipt.anchor_status,
    }


def _error(status: int, code: str, detail: object = None, headers: dict | None = None):
    body: dict = {"error": code}
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, headers=headers)


def _reject_constant(name: str) -> None:
    raise ValueError(f"JSON constant not allowed: {name}")


async def _read_limited(request: Request) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_errors(exc: ValidationError) -> list[dict]:
    # Never echo the rejected input (audit data, NaN or surrogates would break the 422).
    def safe(part: object) -> object:
        if isinstance(part, int) and not isinstance(part, bool):
            return part
        return str(part).encode("utf-8", "backslashreplace").decode("utf-8")

    return [
        {"loc": [safe(p) for p in e["loc"]], "msg": safe(e["msg"])} for e in exc.errors()[:20]
    ]


router = APIRouter(tags=["Acquisition (V2)"])


@router.post(
    "/api/v2/submissions",
    summary="Register a submission of the authenticated source",
    responses={
        200: {"description": "Identical retransmission: current state, nothing written"},
        201: {"description": "New submission committed: one block, anchoring pending"},
        401: {"description": "Missing or wrong source credential"},
        403: {"description": "source_id does not match the authenticated source"},
        409: {"description": "Same submission ID with different content"},
        413: {"description": "Body larger than 1 MiB"},
        422: {"description": "Invalid submission: nothing was written"},
        503: {"description": "New submissions suspended until anchoring is confirmed"},
    },
)
async def submit_v2(request: Request) -> JSONResponse:
    components = get_v2(request)
    if components is None:
        return _error(503, "service_not_configured")
    credential = components.credential
    if not source_matches(credential, request.headers.get("authorization")):
        return _error(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    raw = await _read_limited(request)
    if raw is None:
        return _error(413, "payload_too_large")
    try:
        document = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return _error(422, "invalid_json")
    if isinstance(document, dict):
        declared = document.get("source_id")
        if isinstance(declared, str) and declared != credential.source_id:
            log.warning("source_id mismatch: declared %r", declared[:128])
            return _error(403, "source_mismatch")
    try:
        body = SubmissionIn.model_validate_json(raw)
    except ValidationError as exc:
        return _error(422, "invalid_submission", _safe_errors(exc))
    if body.source_id != credential.source_id:  # defence in depth
        return _error(403, "source_mismatch")
    try:
        outcome = await run_in_threadpool(components.acquisition.submit, body.to_domain())
    except SubmissionConflict:
        return _error(409, "submission_conflict")
    except GateClosed:
        return _error(
            503, "acquisition_suspended", headers={"Retry-After": str(RETRY_AFTER_SECONDS)}
        )
    except Exception:
        log.exception("acquisition failed for %s/%s", body.source_id, body.submission_id)
        return _error(500, "persistence_error")
    return JSONResponse(
        receipt_json(outcome.receipt), status_code=201 if outcome.created else 200
    )
