from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import ai, assets, auth, meta, projects, story
from app.config import get_settings
from app.db import dispose_engine, get_engine
from app.logging_setup import configure_logging


async def sync_ai_registry() -> None:
    from app.ai.bootstrap import sync_registry
    from app.db import session_factory

    async with session_factory()() as session:
        await sync_registry(session)
        await session.commit()

log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.environment == "production" and s.secret_key.get_secret_value().startswith("dev-insecure"):
        raise RuntimeError("SECRET_KEY must be set in production")
    s.storage_path.mkdir(parents=True, exist_ok=True)
    s.work_path.mkdir(parents=True, exist_ok=True)
    await sync_ai_registry()
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.environment != "test":
        configure_logging()
    app = FastAPI(title="Studio API", version="0.1.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo raw input back (may contain large or sensitive payloads).
        errors = [{"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", extra={"path": request.url.path})
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    for r in (auth.router, meta.router, projects.router, story.router, assets.router, ai.router):
        app.include_router(r)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
