"""Authenticated HTTP endpoint for the V3 administrator dashboard."""

from collections.abc import Callable

from fastapi import APIRouter, Request

from fastapi.responses import JSONResponse

from app.adapters.api.v2_admin import _api_session
from app.application.ports.inbound import ManageSystemPort
from app.application.ports.v3 import CycleBusy
from app.application.use_cases.manage_system import WorkerUnavailable


def build_dashboard_router(resolve: Callable[[], ManageSystemPort]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v3/admin/dashboard", tags=["Administration (V3)"])
    def get_dashboard(request: Request):
        _, admin, error = _api_session(request, mutating=False)
        if error is not None:
            return error
        try:
            return resolve().dashboard(admin)
        except PermissionError:
            return JSONResponse({"error": "forbidden"}, status_code=403)

    @router.post("/api/v3/admin/blocks/{block_id}/recover", status_code=202, tags=["Administration (V3)"])
    def recover(request: Request, block_id: int):
        v2, admin, error = _api_session(request, mutating=True)
        if error is not None:
            return error
        try:
            queued = resolve().recover(admin, block_id)
        except WorkerUnavailable:
            return JSONResponse({"error": "worker_unavailable"}, status_code=503)
        except PermissionError:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        except CycleBusy:
            return JSONResponse({"error": "audit_active"}, status_code=409)
        if not queued:
            return JSONResponse({"error": "block_not_recoverable"}, status_code=409)
        return {"block_id": block_id, "queued": True}

    return router
