"""Backend entry point: ``uvicorn app.main:app``.

V2 routes are always registered: ``POST /api/v2/submissions`` (authenticated source)
and the administrative console (``/login``, ``/auth/*``, ``/admin``,
``/api/v2/admin/*``). Their objects are built in the lifespan and stored on
``app.state.v2``, so creating the application never opens the database pool.

The V1 test route ``POST /test/submissions`` (no authentication) is enabled only when
``APP_ENV=development``; in any other case (including an unset variable) it is not
registered. The V2 profile runs with ``APP_ENV=production``.
"""

from __future__ import annotations

import os
from functools import partial
from pathlib import Path
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse

from app.adapters.api import acquisition, v2_acquisition, v2_admin
from app.adapters.api import v3_dashboard, v3_reports, v3_verify
from app.adapters.exchange_rates import CachedEthEurRateProvider
from app.application.use_cases.manage_system import ManageSystemUseCase
from app.application.use_cases.v3_reports import ReportConsultationService
from app.infrastructure.bootstrap import Container, build_container

DEVELOPMENT = "development"

_CONSOLE_PREFIXES = ("/login", "/auth/", "/admin", "/api/v2/admin", "/api/v3/admin", "/console/")
_CONSOLE_HEADERS = {
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}


def create_app(
    app_env: str | None = None,
    container_factory: Callable[[], Container] = build_container,
    *, register_v3: bool = True,
) -> FastAPI:
    env = os.environ.get("APP_ENV", "") if app_env is None else app_env

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = container_factory()
        app.state.register_log = container.register_log
        app.state.v2 = container.v2
        if container.v3_audit is not None:
            app.state.v3_audit = container.v3_audit
        reader = getattr(app.state, "dashboard_summary", None)
        queue = None
        queries = None
        if container.pool is not None and container.v3_audit is not None:
            from app.adapters.persistence.v3_block_page import block_page
            from app.adapters.persistence.v3_dashboard_store import dashboard_summary
            from app.adapters.persistence.v2_anchors import PostgresAnchorStore
            if container.v2 is not None and container.v2.worker is not None:
                queue = PostgresAnchorStore(container.pool).request_recovery
            reader = partial(dashboard_summary, container.pool)
            queries = ReportConsultationService(
                container.v3_audit.reports,
                partial(block_page, container.pool),
                rate_provider=CachedEthEurRateProvider(),
            )
        app.state.management = (
            ManageSystemUseCase(
                reader, queue, container.v2.audit,
                events=container.v3_audit.events if container.v3_audit else None,
                reports=queries,
            )
            if reader is not None and container.v2 is not None else None
        )
        if queries is not None and app.state.management is not None:
            app.state.v3_reports = v3_reports.V3ReportsContext(app.state.management)
        loop = container.v2.worker_loop if container.v2 else None
        if loop is not None:
            loop.start()
        try:
            yield
        finally:
            if loop is not None:
                loop.stop()
            container.close()

    app = FastAPI(title="TrustLog Chain", version="0.3.0", lifespan=lifespan)
    app.add_exception_handler(
        RequestValidationError, acquisition.request_validation_exception_handler
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # The strict CSP only on console pages: /docs loads Swagger UI assets.
        if request.url.path.startswith(_CONSOLE_PREFIXES):
            for name, value in _CONSOLE_HEADERS.items():
                response.headers[name] = value
        if request.url.path.startswith("/console/"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        v2 = getattr(request.app.state, "v2", None)
        if v2 is not None and v2.cookies.secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    app.include_router(v2_acquisition.router)
    app.include_router(v2_admin.router)

    if register_v3:
        def management():
            service = app.state.management
            if service is None:
                raise HTTPException(503, "Dashboard unavailable")
            return service

        app.include_router(v3_dashboard.build_dashboard_router(management))
        app.include_router(v3_verify.router)
        app.include_router(v3_reports.router)

        static = Path(__file__).parent / "static" / "v3"
        assets = {
            "shared/style.css", "shared/console.mjs", "shared/model.mjs",
            "login/page.mjs", "login/demo.mjs", "login/session.mjs", "dashboard/api.mjs",
            "dashboard/live.mjs", "verify/page.mjs", "verify/model.mjs", "reports/page.mjs",
        }

        @app.get("/console/", include_in_schema=False)
        def console():
            return FileResponse(static / "console.html", media_type="text/html")

        @app.get("/console/{asset:path}", include_in_schema=False)
        def console_asset(asset: str):
            if asset not in assets:
                raise HTTPException(404)
            return FileResponse(static / asset, media_type=(
                "text/javascript" if asset.endswith(".mjs") else "text/css"
            ))

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/console/" if register_v3 else "/admin", status_code=303)

    if env == DEVELOPMENT:
        app.include_router(acquisition.router)
    return app


app = create_app()
