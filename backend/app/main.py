
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import settings
from backend.app.db.session import engine
from backend.app.api.v1.router import router as api_v1_router
from backend.app.services.autopay import process_autopays
from backend.app.services.observability import flush_traces
from backend.app.mcp.server import mcp, mcp_app

logger = logging.getLogger(__name__)


def configure_cors_middleware(app: FastAPI, origins: list[str]) -> None:
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    stopped = asyncio.Event()

    async def run_scheduler():
        while not stopped.is_set():
            try:
                await asyncio.to_thread(process_autopays)
            except Exception:
                # The next poll retries pending reminder and occurrence work.
                logger.exception("Recurring autopay scheduler poll failed")
            try:
                await asyncio.wait_for(stopped.wait(), timeout=60)
            except asyncio.TimeoutError:
                continue

    task = asyncio.create_task(run_scheduler())
    try:
        if settings.mcp_enabled:
            async with mcp.session_manager.run():
                yield
        else:
            yield
    finally:
        stopped.set()
        await task
        await asyncio.to_thread(flush_traces)

app = FastAPI(
    title="SplitMate AI API",
    description="Backend API for SplitMate AI expense sharing.",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(api_v1_router, prefix="/api/v1")
if settings.mcp_enabled:
    app.mount("/mcp", mcp_app)
if settings.a2a_enabled:
    from backend.app.a2a.server import build_a2a_app

    app.mount("/a2a", build_a2a_app())
configure_cors_middleware(app, settings.effective_cors_origins)


@app.get("/health", tags=["Health"])
def health_check() -> dict[str, str]:
    return {
        "status": "healthy",
        "service": "SplitMate AI API",
    }


@app.get("/ready", tags=["Health"])
def readiness_check() -> dict[str, str]:
    """Report readiness only when the configured PostgreSQL database responds."""
    if engine is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not configured.",
        )
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    return {"status": "ready", "service": "SplitMate AI API"}
