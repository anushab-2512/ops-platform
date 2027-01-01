"""Protected proxy endpoints for the loopback-only mock notifier admin API.

Enabled only when ``NOTIFIER_ADMIN_PROXY_ENABLED=true`` (e.g. single-port cloud
deploys) so the mock notifier itself can stay bound strictly to ``127.0.0.1``.
All routes on this router sit behind the main app's Basic Auth middleware.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from backend.app.core.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/notifier/admin", tags=["notifier-admin"])


async def _proxy_request(
    method: str,
    upstream_path: str,
    json_body: Any | None = None,
) -> JSONResponse:
    base_url = get_settings().notifier_admin_base_url.rstrip("/")
    url = f"{base_url}{upstream_path}"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.request(method, url, json=json_body)
    except httpx.HTTPError as exc:
        logger.warning("Failed to reach internal notifier", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Internal notifier unavailable") from exc

    try:
        content: Any = resp.json()
    except ValueError:
        content = {"detail": resp.text[:500]}
    return JSONResponse(status_code=resp.status_code, content=content)


@router.get("/health")
async def notifier_health() -> JSONResponse:
    return await _proxy_request("GET", "/health")


@router.get("/deliveries")
async def notifier_deliveries() -> JSONResponse:
    return await _proxy_request("GET", "/admin/deliveries")


@router.post("/fail")
async def notifier_fail(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    return await _proxy_request("POST", "/admin/fail", json_body=body)


@router.post("/reset")
async def notifier_reset() -> JSONResponse:
    return await _proxy_request("POST", "/admin/reset")
