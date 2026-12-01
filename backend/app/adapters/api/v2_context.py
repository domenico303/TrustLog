"""Objects the V2 HTTP adapters need, registered on ``app.state.v2`` at startup.

``app.main`` builds them in the lifespan (like ``app.state.register_log`` in V1), so
creating the application never opens the database pool.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from app.application.use_cases.v2_acquisition import SubmitSubmissionV2
from app.application.use_cases.v2_admin_auth import AdminAuthentication
from app.application.use_cases.v2_anchor_worker import AnchorWorker, WorkerLoop
from app.application.use_cases.v2_audit_trail import LoggingAuditTrail
from app.application.use_cases.v2_integrity import AdminConsole


@dataclass(frozen=True)
class SourceCredential:
    """Credential of the single V2 source (TRUSTLOG_SOURCE_ID + source_api_key secret)."""

    source_id: str
    api_key: str

    def __post_init__(self) -> None:
        if len(self.api_key) < 32:
            raise ValueError("source_api_key is too short: at least 32 characters")


@dataclass(frozen=True)
class CookiePolicy:
    secure: bool = True
    max_age: int = 8 * 3600


@dataclass
class V2Components:
    credential: SourceCredential
    acquisition: SubmitSubmissionV2
    auth: AdminAuthentication
    console: AdminConsole
    audit: LoggingAuditTrail
    cookies: CookiePolicy
    worker: AnchorWorker | None = None
    worker_loop: WorkerLoop | None = None


def get_v2(request: Request) -> V2Components | None:
    return getattr(request.app.state, "v2", None)
