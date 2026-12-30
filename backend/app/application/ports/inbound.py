"""Inbound contracts for the current acquisition, audit and administration flows."""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from app.domain.v2 import Admin, SubmissionV2

if TYPE_CHECKING:
    from app.application.use_cases.v2_acquisition import AcquisitionOutcome
    from app.application.use_cases.v3_audit import AuditRequest


class RegisterLogPort(Protocol):
    """Authenticated production path. The V1 development port stays separate."""

    def submit(self, submission: SubmissionV2) -> AcquisitionOutcome: ...


class VerifyIntegrityPort(Protocol):
    def execute(self, actor: Admin | None, request: AuditRequest) -> dict: ...


class ReportQueries(Protocol):
    def list_reports(self, admin: Admin | None, *, block_id: int | None = None,
                     offset: int = 0, limit: int = 20) -> dict: ...
    def get_report(self, admin: Admin | None, report_id: str) -> dict: ...
    def list_blocks(self, admin: Admin | None, *, anchor_status: str | None = None,
                    source_id: str | None = None, first: int | None = None,
                    last: int | None = None, offset: int = 0, limit: int = 20) -> dict: ...


class ManageSystemPort(ReportQueries, Protocol):
    def list_events(self, actor: Admin | None, *, source_id: str | None = None,
                    submission_id: str | None = None, block_id: int | None = None,
                    offset: int = 0, limit: int = 50) -> dict: ...
    def dashboard(self, actor: Admin | None) -> dict: ...
    def recover(self, actor: Admin | None, block_id: int) -> bool: ...
