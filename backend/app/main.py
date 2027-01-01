"""FastAPI application entry point (Phase 1 shell with health probes)."""

from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.devices import router as devices_router
from backend.app.api.health import router as health_router
from backend.app.api.incidents import router as incidents_router
from backend.app.api.ingest import router as ingest_router
from backend.app.api.rules import router as rules_router
from backend.app.core.config import get_settings
from backend.app.core.logging import configure_logging, device_id_var, event_id_var, request_id_var

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="Real-Time Operations Platform",
        version="0.1.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        req_token = request_id_var.set(req_id)
        dev_token = device_id_var.set(None)
        evt_token = event_id_var.set(None)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_var.reset(req_token)
            device_id_var.reset(dev_token)
            event_id_var.reset(evt_token)

    app.include_router(health_router)
    app.include_router(devices_router)
    app.include_router(ingest_router)
    app.include_router(rules_router)
    app.include_router(incidents_router)
    logger.info("Application initialized", extra={"app_env": settings.app_env})
    return app


app = create_app()
