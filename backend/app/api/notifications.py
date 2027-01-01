"""Notification outbox listing and manual retry routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.db.session import get_db
from backend.app.schemas.notifications import NotificationResponse
from backend.app.services.notifications import (
    NotificationConflictError,
    NotificationNotFoundError,
    NotificationService,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationResponse])
def list_notifications(
    status_filter: str | None = Query(default=None, alias="status"),
    incident_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[NotificationResponse]:
    service = NotificationService(db)
    try:
        return service.list_notifications(
            status=status_filter,
            incident_id=incident_id,
            limit=limit,
        )
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_notifications", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{notification_id}/retry", response_model=NotificationResponse)
def retry_notification(
    notification_id: int,
    db: Session = Depends(get_db),
) -> NotificationResponse:
    service = NotificationService(db)
    try:
        return service.retry_notification(notification_id)
    except NotificationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotificationConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during retry_notification", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
