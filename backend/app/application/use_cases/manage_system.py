"""Administration policies for V3. Storage owns atomic locking and state updates."""
from app.application.ports.inbound import ReportQueries
from app.application.use_cases.v3_audit import ListEvents
from app.application.use_cases.v3_reports import DEFAULT_PAGE_LIMIT
from app.application.ports.v3 import DashboardReader, RecoveryQueue
from app.application.use_cases.v2_audit_trail import AuditTrail
from app.domain.v2 import Admin


class WorkerUnavailable(Exception):
    pass


class ManageSystemUseCase:
    def __init__(
        self, reader: DashboardReader, queue: RecoveryQueue | None, trail: AuditTrail,
        *, events: ListEvents | None = None, reports: ReportQueries | None = None,
    ):
        self._events = events
        self._reports = reports
        self._reader = reader
        self._queue = queue
        self._trail = trail

    @staticmethod
    def _authorize(actor: Admin | None) -> Admin:
        if actor is None or not actor.active:
            raise PermissionError("active administrator required")
        return actor

    def list_events(self, actor: Admin | None, *, source_id: str | None = None,
                    submission_id: str | None = None, block_id: int | None = None,
                    offset: int = 0, limit: int = 50) -> dict:
        admin = self._authorize(actor)
        if self._events is None:
            raise RuntimeError("event catalog unavailable")
        return self._events.execute(admin, source_id=source_id, submission_id=submission_id,
                                    block_id=block_id, offset=offset, limit=limit)

    def _queries(self, admin: Admin | None) -> ReportQueries:
        self._authorize(admin)
        if self._reports is None:
            raise RuntimeError("report queries unavailable")
        return self._reports

    def list_reports(self, admin: Admin | None, *, block_id: int | None = None,
                     offset: int = 0, limit: int = DEFAULT_PAGE_LIMIT) -> dict:
        return self._queries(admin).list_reports(admin, block_id=block_id, offset=offset, limit=limit)

    def get_report(self, admin: Admin | None, report_id: str) -> dict:
        return self._queries(admin).get_report(admin, report_id)

    def list_blocks(self, admin: Admin | None, *, anchor_status: str | None = None,
                    source_id: str | None = None, first: int | None = None,
                    last: int | None = None, offset: int = 0, limit: int = DEFAULT_PAGE_LIMIT) -> dict:
        return self._queries(admin).list_blocks(
            admin, anchor_status=anchor_status, source_id=source_id,
            first=first, last=last, offset=offset, limit=limit,
        )

    def dashboard(self, actor: Admin | None) -> dict:
        self._authorize(actor)
        return self._reader()

    def recover(self, actor: Admin | None, block_id: int) -> bool:
        admin = self._authorize(actor)
        if self._queue is None:
            raise WorkerUnavailable()
        queued = self._queue(block_id)
        self._trail.record(admin.login, "request_recovery", str(block_id),
                           "queued" if queued else "rejected")
        return queued
