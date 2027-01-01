"""Batch event ingestion route."""

from __future__ import annotations

import json
import logging
import random
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.logging import request_id_var
from backend.app.db.models import ActivityLog, ChangeFeed, utc_now
from backend.app.db.repositories.events import EventRepository
from backend.app.db.session import get_db, is_retryable_db_lock_error
from backend.app.schemas.incidents import DeadEventResponse
from backend.app.schemas.ingestion import EventBatchResponse, RecentEventItem, RejectedEventItem
from backend.app.services.ingestion import (
    AuthenticationError,
    BacklogLimitError,
    IngestionService,
    InvalidRequestError,
    PayloadTooLargeError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/events", tags=["ingestion"])
_MAX_LOCK_RETRIES = 6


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
    #    Retry MySQL deadlocks/lock waits transparently without failing the client.
    for lock_attempt in range(_MAX_LOCK_RETRIES):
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
            if is_retryable_db_lock_error(exc) and lock_attempt < _MAX_LOCK_RETRIES - 1:
                logger.warning(
                    "Retryable DB lock error during ingestion; retrying batch",
                    extra={"device_id": device.id, "lock_attempt": lock_attempt + 1},
                )
                time.sleep(0.05 * (lock_attempt + 1) + random.uniform(0, 0.05))
                continue
            logger.error("Database unavailable during batch ingestion", extra={"error": str(exc)})
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "Database unavailable"},
            )


@router.get("/recent", response_model=list[RecentEventItem])
def list_recent_events(
    limit: int = Query(default=100, ge=1, le=500),
    device_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
) -> list[RecentEventItem]:
    repo = EventRepository(db)
    try:
        rows = repo.list_recent_events(limit=limit, device_id=device_id, status=status_filter)
        return [RecentEventItem.model_validate(r) for r in rows]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_recent_events", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/rejected", response_model=list[RejectedEventItem])
def list_rejected_events(
    limit: int = Query(default=100, ge=1, le=500),
    device_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[RejectedEventItem]:
    repo = EventRepository(db)
    try:
        rows = repo.list_rejected_events(limit=limit, device_id=device_id)
        return [RejectedEventItem.model_validate(r) for r in rows]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_rejected_events", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/dead", response_model=list[DeadEventResponse])
def list_dead_events(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[DeadEventResponse]:
    repo = EventRepository(db)
    try:
        rows = repo.list_dead_events(limit=limit)
        return [DeadEventResponse.model_validate(r) for r in rows]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_dead_events", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{event_pk}/retry", response_model=DeadEventResponse)
def retry_dead_event(event_pk: int, db: Session = Depends(get_db)) -> DeadEventResponse:
    repo = EventRepository(db)
    try:
        updated = repo.atomic_retry_dead_event(event_pk)
        if updated == 0:
            existing = repo.get_by_pk(event_pk)
            if existing is None:
                raise HTTPException(status_code=404, detail=f"Event {event_pk} not found")
            raise HTTPException(
                status_code=409,
                detail=f"Event {event_pk} is in status '{existing.status}', not 'dead'",
            )
        event = repo.get_by_pk(event_pk)
        assert event is not None
        now = utc_now()
        repo.add_activity(
            ActivityLog(
                category="device",
                action="event.retried",
                entity_type="event",
                entity_id=event.event_id,
                device_id=event.device_id,
                actor_type="operator",
                actor_id=None,
                summary=f"Manually queued dead event '{event.event_id}' for retry.",
                details={"event_pk": event.id},
                created_at=now,
            )
        )
        repo.add_change(
            ChangeFeed(
                entity_type="event",
                entity_id=event.event_id,
                action="retried",
                payload={"id": event.id, "event_id": event.event_id, "status": "pending"},
                created_at=now,
            )
        )
        db.commit()
        return DeadEventResponse.model_validate(event)
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during retry_dead_event", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
