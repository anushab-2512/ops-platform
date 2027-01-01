"""FastAPI application entry point (Phase 1 shell with health probes)."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os
import socket
import threading
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.devices import router as devices_router
from backend.app.api.health import router as health_router
from backend.app.api.incidents import router as incidents_router
from backend.app.api.ingest import router as ingest_router
from backend.app.api.notifications import router as notifications_router
from backend.app.api.rules import router as rules_router
from backend.app.api.stream import metrics_router, router as stream_router
from backend.app.core.config import get_settings
from backend.app.core.logging import configure_logging, device_id_var, event_id_var, request_id_var
from backend.app.db.session import get_session_factory
from backend.app.services.heartbeats import mark_heartbeat_down, record_heartbeat

logger = logging.getLogger(__name__)


def _start_api_heartbeat_thread(stop_event: threading.Event, interval_s: int, stale_s: int) -> threading.Thread:
    instance_id = f"{socket.gethostname()}:{os.getpid()}"

    def _beat() -> None:
        try:
            while not stop_event.is_set():
                try:
                    with get_session_factory()() as session:
                        record_heartbeat(
                            session,
                            component="api",
                            instance_id=instance_id,
                            stale_seconds=stale_s,
                        )
                        session.commit()
                except SQLAlchemyError as exc:
                    logger.warning("Failed to record API heartbeat", extra={"error": str(exc)})
                stop_event.wait(timeout=interval_s)
        finally:
            try:
                with get_session_factory()() as session:
                    mark_heartbeat_down(session, component="api", instance_id=instance_id)
                    session.commit()
            except SQLAlchemyError:
                pass

    thread = threading.Thread(target=_beat, name="api-heartbeat", daemon=True)
    thread.start()
    return thread


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = threading.Event()
        hb_thread = _start_api_heartbeat_thread(
            stop_event,
            interval_s=settings.heartbeat_interval_seconds,
            stale_s=settings.heartbeat_stale_seconds,
        )
        try:
            yield
        finally:
            stop_event.set()
            hb_thread.join(timeout=2.0)

    app = FastAPI(
        title="Real-Time Operations Platform",
        version="0.1.0",
        lifespan=lifespan,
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
    app.include_router(notifications_router)
    app.include_router(stream_router)
    app.include_router(metrics_router)
    logger.info("Application initialized", extra={"app_env": settings.app_env})
    return app


app = create_app()
