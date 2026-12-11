import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes import invoices, sync, xero
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.db.session import build_engine, build_session_factory

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Run with: uvicorn app.main:create_app --factory"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        app.state.settings = settings or Settings()
        if app.state.settings.token_encryption_key is None:
            logger.warning("TOKEN_ENCRYPTION_KEY is not set: tokens are stored unencrypted")
        engine = build_engine(app.state.settings.database_url)
        app.state.sessions = build_session_factory(engine)
        with httpx.Client(timeout=20.0, headers={"Accept": "application/json"}) as client:
            app.state.http = client
            yield
        engine.dispose()

    app = FastAPI(title="Precoro to Xero sync", lifespan=lifespan)

    @app.exception_handler(AppError)
    def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "message": exc.message, "details": exc.details},
        )

    app.include_router(xero.router)
    app.include_router(sync.router)
    app.include_router(invoices.router)
    return app
