"""HTTP transport for the V3 reports use case."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from app.adapters.api.v2_admin import SESSION_COOKIE
from app.adapters.api.v2_context import get_v2
from app.application.ports.inbound import ReportQueries
from app.application.ports.v3 import ReportStore
from app.application.use_cases.v3_reports import (
    DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, ReportConsultationService,
    ReportNotFoundError, UnauthorizedAdminError, _report_sort_key,
)
from app.domain.v2 import Admin



@dataclass(frozen=True)
class V3ReportsContext:
    service: ReportQueries
    resolve_admin: Callable[[Request], Admin | None] | None = None


def _resolve_admin(request: Request, ctx: V3ReportsContext) -> Admin | None:
    if ctx.resolve_admin is not None:
        return ctx.resolve_admin(request)
    v2 = get_v2(request)
    if v2 is None:
        return None
    token = request.cookies.get(SESSION_COOKIE)
    return v2.auth.resolve(token)


def _get_reports_context(request: Request) -> V3ReportsContext | None:
    return getattr(request.app.state, "v3_reports", None)


def _authenticate(request: Request) -> tuple[V3ReportsContext | None, Admin | None, JSONResponse | None]:
    ctx = _get_reports_context(request)
    if ctx is None:
        return None, None, JSONResponse({"error": "service_not_configured"}, status_code=503)
    admin = _resolve_admin(request, ctx)
    if admin is None:
        return None, None, JSONResponse({"error": "unauthorized"}, status_code=401)
    if not admin.active:
        return None, None, JSONResponse({"error": "forbidden"}, status_code=403)
    return ctx, admin, None


router = APIRouter(tags=["Reports (V3)"])


@router.get("/api/v3/admin/reports")
def api_list_reports(
    request: Request,
    block_id: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.list_reports(
            admin, block_id=block_id, offset=offset, limit=limit
        )
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_query", "detail": str(exc)}, status_code=422)


@router.get("/api/v3/admin/reports/{report_id}")
def api_get_report(request: Request, report_id: str):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.get_report(admin, report_id)
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ReportNotFoundError:
        return JSONResponse({"error": "report_not_found"}, status_code=404)


@router.get("/api/v3/admin/blocks")
def api_list_blocks(
    request: Request,
    anchor_status: str | None = Query(default=None),
    source_id: str | None = Query(default=None),
    first: int | None = Query(default=None, ge=1),
    last: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.list_blocks(
            admin,
            anchor_status=anchor_status,
            source_id=source_id,
            first=first,
            last=last,
            offset=offset,
            limit=limit,
        )
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_query", "detail": str(exc)}, status_code=422)


# Isolated test helpers retained for existing V3 clients.
def _report_matches_block(report: dict[str, Any], block_id: int) -> bool:
    coverage = report.get("coverage") or {}
    for field in ("expected_ids", "examined_ids", "missing_ids", "unchecked_ids"):
        ids = coverage.get(field) or []
        if block_id in ids:
            return True
    for item in report.get("selection") or []:
        if isinstance(item, dict) and item.get("block_id") == block_id:
            return True
    for finding in report.get("findings") or []:
        if isinstance(finding, dict) and finding.get("block_id") == block_id:
            return True
    rng = report.get("range") or {}
    first = rng.get("first")
    last = rng.get("last")
    if isinstance(first, int) and isinstance(last, int) and first <= block_id <= last:
        return True
    return False


class InMemoryReportStore:
    """In-memory implementation of ``app.application.ports.v3.ReportStore`` for isolated tests."""

    def __init__(self, initial: list[dict[str, Any]] | None = None) -> None:
        self._reports: dict[str, dict[str, Any]] = {}
        for item in initial or []:
            self.save(item)

    def save(self, report: dict) -> None:
        report_id = str(report.get("report_id") or "").strip()
        if not report_id:
            raise ValueError("report_id is required")
        self._reports[report_id] = deepcopy(report)

    def get(self, report_id: str) -> dict | None:
        doc = self._reports.get(report_id)
        return deepcopy(doc) if doc is not None else None

    def recent(
        self, *, block_id: int | None, offset: int, limit: int
    ) -> tuple[list[dict], int]:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if limit < 1 or limit > MAX_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
        rows = list(self._reports.values())
        if block_id is not None:
            rows = [r for r in rows if _report_matches_block(r, block_id)]
        rows.sort(key=_report_sort_key, reverse=True)
        total = len(rows)
        page = [deepcopy(r) for r in rows[offset : offset + limit]]
        return page, total


def create_reports_test_app(
    report_store: ReportStore,
    list_blocks: Callable[..., Any],
    *,
    resolve_admin: Callable[[Request], Admin | None],
) -> FastAPI:
    """Build an isolated FastAPI app exposing only the V3 Reports router for branch tests."""
    app = FastAPI(title="TrustLog V3 Reports (isolated test app)")
    service = ReportConsultationService(report_store, list_blocks)
    app.state.v3_reports = V3ReportsContext(service=service, resolve_admin=resolve_admin)
    app.include_router(router)
    return app
