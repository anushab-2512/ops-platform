"""FastAPI application entry point."""

from __future__ import annotations

import base64
import binascii
from contextlib import asynccontextmanager
import hmac
import logging
import os
from pathlib import Path
import socket
import threading
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.devices import router as devices_router
from backend.app.api.health import router as health_router
from backend.app.api.incidents import router as incidents_router
from backend.app.api.ingest import router as ingest_router
from backend.app.api.notifications import router as notifications_router
from backend.app.api.notifier_proxy import router as notifier_proxy_router
from backend.app.api.rules import router as rules_router
from backend.app.api.stream import metrics_router, router as stream_router
from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import configure_logging, device_id_var, event_id_var, request_id_var
from backend.app.db.session import get_session_factory
from backend.app.services.heartbeats import mark_heartbeat_down, record_heartbeat

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_RESERVED_SPA_PREFIXES = ("api/", "health/", "admin/")
_RESERVED_SPA_EXACT = frozenset({"api", "health", "metrics", "admin"})
_BASIC_AUTH_HEADER = 'Basic realm="Ops Platform", charset="UTF-8"'


def _is_basic_auth_exempt(method: str, path: str) -> bool:
    """Paths allowed without operator Basic Auth when public protection is enabled."""
    if path == "/health/live" and method in ("GET", "HEAD"):
        return True
    # Device ingestion authenticates per-device via X-Device-Key, not operator Basic Auth.
    if path == "/api/v1/events" and method == "POST":
        return True
    return False


def _verify_basic_auth_header(
    auth_header: str | None,
    expected_username: str,
    expected_password: str,
) -> bool:
    if not auth_header:
        return False
    scheme, _, encoded = auth_header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    user_ok = hmac.compare_digest(username.encode("utf-8"), expected_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))
    return bool(user_ok & pass_ok)


def _mount_frontend_spa(app: FastAPI, dist_dir_setting: str) -> None:
    dist_path = Path(dist_dir_setting)
    if not dist_path.is_absolute():
        dist_path = PROJECT_ROOT / dist_path
    dist_root = dist_path.resolve()
    index_file = dist_root / "index.html"
    if not index_file.is_file():
        logger.warning(
            "SERVE_FRONTEND enabled, but index.html not found",
            extra={"frontend_dist_dir": str(dist_root)},
        )
        return

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        normalized = full_path.lstrip("/")
        if normalized in _RESERVED_SPA_EXACT or normalized.startswith(_RESERVED_SPA_PREFIXES):
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        if normalized:
            candidate = (dist_root / normalized).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index_file)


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


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = threading.Event()
        hb_thread = _start_api_heartbeat_thread(
            stop_event,
            interval_s=cfg.heartbeat_interval_seconds,
            stale_s=cfg.heartbeat_stale_seconds,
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
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if cfg.basic_auth_enabled:
        expected_user = cfg.basic_auth_username
        expected_pass = cfg.basic_auth_password

        @app.middleware("http")
        async def basic_auth_middleware(request: Request, call_next) -> Response:
            if _is_basic_auth_exempt(request.method, request.url.path):
                return await call_next(request)
            if not _verify_basic_auth_header(
                request.headers.get("Authorization"),
                expected_user,
                expected_pass,
            ):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required"},
                    headers={"WWW-Authenticate": _BASIC_AUTH_HEADER},
                )
            return await call_next(request)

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
    if cfg.notifier_admin_proxy_enabled:
        app.include_router(notifier_proxy_router)
    app.include_router(stream_router)
    app.include_router(metrics_router)

    if cfg.serve_frontend:
        _mount_frontend_spa(app, cfg.frontend_dist_dir)

    logger.info(
        "Application initialized",
        extra={
            "app_env": cfg.app_env,
            "basic_auth_enabled": cfg.basic_auth_enabled,
            "serve_frontend": cfg.serve_frontend,
            "notifier_admin_proxy_enabled": cfg.notifier_admin_proxy_enabled,
        },
    )
    return app


app = create_app()
