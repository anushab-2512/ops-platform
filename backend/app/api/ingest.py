"""Batch event ingestion route."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.logging import request_id_var
from backend.app.db.session import get_db
from backend.app.schemas.ingestion import EventBatchResponse
from backend.app.services.ingestion import (
    AuthenticationError,
    BacklogLimitError,
    IngestionService,
    InvalidRequestError,
    PayloadTooLargeError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/events", tags=["ingestion"])


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """Read request body without buffering unbounded bytes in memory."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise PayloadTooLargeError(
                    f"Request body exceeds maximum {max_bytes} bytes"
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(f"Request body exceeds maximum {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "",
    response_model=EventBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a batch of device events",
)
async def ingest_events(
    request: Request,
    x_device_key: str | None = Header(default=None, alias="X-Device-Key"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    service = IngestionService(db, settings)
    req_id = request_id_var.get() or request.headers.get("X-Request-ID") or ""

    # 1. Enforce max request size before buffering/parsing JSON.
    try:
        raw_body = await _read_bounded_body(request, settings.max_request_bytes)
    except PayloadTooLargeError as exc:
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={"detail": str(exc)},
        )

    # 2. Authenticate X-Device-Key (returns 503 if MySQL is down).
    try:
        device = service.authenticate_device(x_device_key)
    except AuthenticationError as exc:
        try:
            service.record_unauthenticated_rejection(str(exc), request_id=req_id)
        except SQLAlchemyError:
            db.rollback()
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(exc)},
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during device authentication", extra={"error": str(exc)})
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database unavailable"},
        )

    # 3. Parse JSON body; store bounded raw body for authenticated devices on invalid JSON.
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        reason = f"Invalid JSON body: {exc}"
        try:
            service.record_invalid_body_rejection(device, raw_body, reason, request_id=req_id)
        except SQLAlchemyError:
            db.rollback()
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "Database unavailable"},
            )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": reason},
        )

    if not isinstance(body, dict) or not isinstance(body.get("events"), list):
        reason = "Request body must be a JSON object with an 'events' array"
        try:
            service.record_invalid_body_rejection(device, raw_body, reason, request_id=req_id)
        except SQLAlchemyError:
            db.rollback()
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "Database unavailable"},
            )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": reason},
        )

    # 4. Validate, deduplicate, persist, update device state, and commit before replying 202.
    try:
        response = service.ingest_batch(device, body["events"], request_id=req_id)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=response.model_dump(mode="json"),
        )
    except InvalidRequestError as exc:
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": str(exc)},
        )
    except PayloadTooLargeError as exc:
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={"detail": str(exc)},
        )
    except BacklogLimitError as exc:
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc)},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    except AuthenticationError as exc:
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(exc)},
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during batch ingestion", extra={"error": str(exc)})
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database unavailable"},
        )
