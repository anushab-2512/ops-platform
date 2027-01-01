"""Health check routes (liveness and database readiness)."""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.session import check_db_ready

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
def health_live() -> dict[str, str]:
    """Process liveness probe (does not query external dependencies)."""
    return {"status": "ok"}


@router.get("/ready")
def health_ready() -> JSONResponse:
    """Readiness probe verifying MySQL connectivity."""
    try:
        ready = check_db_ready()
    except SQLAlchemyError as exc:
        logger.warning("Readiness check failed: database unavailable", extra={"error": str(exc)})
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": "down"},
        )

    if not ready:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": "down"},
        )
    return JSONResponse(status_code=200, content={"status": "ok", "database": "up"})
