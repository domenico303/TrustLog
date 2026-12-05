"""Authenticated HTTP endpoint for the V3 administrator dashboard."""

from collections.abc import Callable

from fastapi import APIRouter, Request

from app.adapters.api.v2_admin import _api_session


def build_dashboard_router(read_summary: Callable[[], dict]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v3/admin/dashboard", tags=["Administration (V3)"])
    def get_dashboard(request: Request):
        _, _, error = _api_session(request, mutating=False)
        if error is not None:
            return error
        return read_summary()

    return router
