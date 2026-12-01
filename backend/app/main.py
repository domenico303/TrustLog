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
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse

from app.adapters.api import acquisition, v2_acquisition, v2_admin
from app.infrastructure.bootstrap import Container, build_container

DEVELOPMENT = "development"

_CONSOLE_PREFIXES = ("/login", "/auth/", "/admin", "/api/v2/admin")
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
) -> FastAPI:
    env = os.environ.get("APP_ENV", "") if app_env is None else app_env

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = container_factory()
        app.state.register_log = container.register_log
        app.state.v2 = container.v2
        loop = container.v2.worker_loop if container.v2 else None
        if loop is not None:
            loop.start()
        try:
            yield
        finally:
            if loop is not None:
                loop.stop()
            container.close()

    app = FastAPI(title="TrustLog Chain", version="0.2.0", lifespan=lifespan)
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
        v2 = getattr(request.app.state, "v2", None)
        if v2 is not None and v2.cookies.secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    app.include_router(v2_acquisition.router)
    app.include_router(v2_admin.router)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/admin", status_code=303)

    if env == DEVELOPMENT:
        app.include_router(acquisition.router)
    return app


app = create_app()
