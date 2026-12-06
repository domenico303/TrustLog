"""Authenticated HTTP endpoint for the V3 administrator dashboard."""

from collections.abc import Callable

from fastapi import APIRouter, Request

from fastapi.responses import JSONResponse

from app.adapters.api.v2_admin import _api_session
from app.application.ports.v3 import CycleBusy


def build_dashboard_router(read_summary: Callable[[], dict]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v3/admin/dashboard", tags=["Administration (V3)"])
    def get_dashboard(request: Request):
        _, _, error = _api_session(request, mutating=False)
        if error is not None:
            return error
        return read_summary()

    @router.post("/api/v3/admin/blocks/{block_id}/recover", status_code=202, tags=["Administration (V3)"])
    def recover(request: Request, block_id: int):
        v2, admin, error = _api_session(request, mutating=True)
        if error is not None:
            return error
        enqueue = getattr(request.app.state, "request_recovery", None)
        if enqueue is None or v2.worker is None:
            return JSONResponse({"error": "worker_unavailable"}, status_code=503)
        try:
            queued = enqueue(block_id)
        except CycleBusy:
            return JSONResponse({"error": "audit_active"}, status_code=409)
        v2.audit.record(admin.login, "request_recovery", str(block_id), "queued" if queued else "rejected")
        if not queued:
            return JSONResponse({"error": "block_not_recoverable"}, status_code=409)
        return {"block_id": block_id, "queued": True}

    return router
