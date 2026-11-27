"""Inbound HTTP adapter for the V1 test acquisition.

Exposes ``POST /test/submissions``; ``app.main`` includes this router only
when ``APP_ENV=development``.

Responsibilities:

1. validate the JSON body (every field of the example on page 7 of the V1
   guide is required);
2. normalise timestamps to UTC;
3. build a domain ``Submission`` and call ``RegisterLogPort``;
4. translate the outcome to HTTP:

   * 201 + JSON receipt after commit;
   * 422 for an invalid request, before any write;
   * 409 for ``DuplicateSubmission`` (V1 test route only: V2 will handle
     identical retransmissions);
   * 500 for ``PersistenceError``, without a receipt.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from app.application.ports.audit_log_repository import (
    DuplicateSubmission,
    PersistenceError,
)
from app.application.ports.register_log import RegisterLogPort
from app.domain.submission import Event, Submission

logger = logging.getLogger(__name__)

# ISO 8601 extended date-time with a mandatory offset: "Z" or "+hh:mm" /
# "-hh:mm". Fractional seconds are allowed down to microseconds.
# re.ASCII: without it \d also matches non-ASCII digits (e.g. "٢٠٢٦").
_ISO_8601_WITH_OFFSET = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",
    re.ASCII,
)

# Literal instead of status.HTTP_422_*: the constant name changed across
# Starlette versions (UNPROCESSABLE_ENTITY -> UNPROCESSABLE_CONTENT).
HTTP_422 = 422


def _parse_utc_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _ISO_8601_WITH_OFFSET.fullmatch(value):
        raise ValueError(
            "timestamp must be an ISO 8601 date-time with a timezone, "
            "e.g. 2026-11-30T09:00:00Z"
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {exc}") from None
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError:
        # e.g. 0001-01-01T00:00:00+01:00: valid ISO 8601, but its UTC instant
        # falls outside datetime's range. Pydantic turns only ValueError into
        # a 422; an OverflowError would become a 500.
        raise ValueError("timestamp is out of range once converted to UTC") from None


def _require_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("value must not be blank")
    return value


NonEmptyStr = Annotated[str, Field(min_length=1), AfterValidator(_require_non_blank)]
UtcTimestamp = Annotated[datetime, BeforeValidator(_parse_utc_timestamp)]


class _StrictModel(BaseModel):
    # strict: no implicit coercion (e.g. 123 -> "123").
    # extra="forbid": an unknown field is an error instead of being silently
    # dropped (silent data loss is unacceptable in an audit log).
    model_config = ConfigDict(strict=True, extra="forbid")


class EventIn(_StrictModel):
    event_id: NonEmptyStr
    timestamp: UtcTimestamp
    payload: dict[str, Any]
    metadata: dict[str, Any]


class SubmissionIn(_StrictModel):
    source_id: NonEmptyStr
    submission_id: NonEmptyStr
    events: list[EventIn] = Field(min_length=1)

    def to_domain(self) -> Submission:
        return Submission(
            source_id=self.source_id,
            submission_id=self.submission_id,
            events=tuple(
                Event(
                    event_id=event.event_id,
                    timestamp=event.timestamp,
                    payload=event.payload,
                    metadata=event.metadata,
                )
                for event in self.events
            ),
        )


class ReceiptOut(BaseModel):
    source_id: str
    submission_id: str
    event_count: int


class ErrorOut(BaseModel):
    detail: str


def _json_safe(value: object) -> str | int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value  # list index in "loc"
    # backslashreplace: a lone surrogate (e.g. in an unknown key) becomes
    # "\ud800" instead of breaking the UTF-8 encoding of the response.
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8")


async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """422 for an invalid request, with ``type``, ``loc`` and ``msg`` only.

    FastAPI's default handler echoes the rejected ``input``. Starlette then
    serialises with ``allow_nan=False`` and UTF-8, so an input with ``NaN``
    or a lone surrogate would turn the 422 into a 500. Not echoing the input
    also keeps audit payloads out of error responses.
    """
    errors = [
        {
            "type": _json_safe(error.get("type", "")),
            "loc": [_json_safe(part) for part in error.get("loc", ())],
            "msg": _json_safe(error.get("msg", "")),
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=HTTP_422, content={"detail": errors})


def get_register_log(request: Request) -> RegisterLogPort:
    """Return the port registered by ``app.main`` at startup."""
    port = getattr(request.app.state, "register_log", None)
    if port is None:
        logger.error("RegisterLogPort is not configured")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Registration service is not configured",
        )
    return port


router = APIRouter(prefix="/test", tags=["Test acquisition (V1)"])


@router.post(
    "/submissions",
    status_code=status.HTTP_201_CREATED,
    response_model=ReceiptOut,
    summary="Register a test submission",
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorOut,
            "description": "Submission already registered (same source_id, submission_id)",
        },
        HTTP_422: {
            "description": "Invalid request: nothing was written",
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "model": ErrorOut,
            "description": "Persistence error: submission not confirmed",
        },
    },
)
def submit_test_submission(
    body: SubmissionIn,
    register_log: Annotated[RegisterLogPort, Depends(get_register_log)],
) -> ReceiptOut:
    # Sync function: FastAPI runs it in its threadpool, so the synchronous
    # repository driver does not block the event loop.
    try:
        submission = body.to_domain()
    except ValueError as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    try:
        receipt = register_log.register(submission)
    except DuplicateSubmission as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Submission already registered: source_id={exc.source_id}, "
                f"submission_id={exc.submission_id}"
            ),
        ) from exc
    except PersistenceError as exc:
        # Details stay in the backend log: SQL is never exposed to the client.
        logger.error(
            "Persistence failed for source_id=%s submission_id=%s",
            submission.source_id,
            submission.submission_id,
            exc_info=exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Submission not registered: persistence error",
        ) from exc

    return ReceiptOut(
        source_id=receipt.source_id,
        submission_id=receipt.submission_id,
        event_count=receipt.event_count,
    )
