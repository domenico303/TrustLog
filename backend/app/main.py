"""Backend entry point: ``uvicorn app.main:app``.

The test route ``POST /test/submissions`` is enabled only when
``APP_ENV=development``; in any other case (including an unset variable) it
is not registered.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from app.adapters.api import acquisition
from app.infrastructure.bootstrap import Container, build_container

DEVELOPMENT = "development"


def create_app(
    app_env: str | None = None,
    container_factory: Callable[[], Container] = build_container,
) -> FastAPI:
    env = os.environ.get("APP_ENV", "") if app_env is None else app_env

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = container_factory()
        app.state.register_log = container.register_log
        try:
            yield
        finally:
            container.close()

    app = FastAPI(title="TrustLog Chain", version="0.1.0", lifespan=lifespan)
    app.add_exception_handler(
        RequestValidationError, acquisition.request_validation_exception_handler
    )
    if env == DEVELOPMENT:
        app.include_router(acquisition.router)
    return app


app = create_app()
