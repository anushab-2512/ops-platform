"""Device registration route.

Limitation (local mode): POST /api/v1/devices does not require operator login.
In a public deployment, operator authentication and authorization must gate this endpoint.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.logging import request_id_var
from backend.app.db.session import get_db
from backend.app.db.repositories.devices import DeviceRepository
from backend.app.schemas.ingestion import (
    DeviceCreateRequest,
    DeviceCreateResponse,
    DeviceListItem,
)
from backend.app.services.ingestion import (
    DeviceAlreadyExistsError,
    IngestionService,
    LocationNotFoundError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/devices", tags=["devices"])


@router.get("", response_model=list[DeviceListItem], summary="List all registered devices")
def list_devices(db: Session = Depends(get_db)) -> list[DeviceListItem]:
    repo = DeviceRepository(db)
    try:
        rows = repo.list_devices_with_locations()
        return [
            DeviceListItem(
                id=dev.id,
                name=dev.name,
                location_id=dev.location_id,
                location_code=loc.code,
                location_name=loc.name,
                device_type=dev.device_type,
                status=dev.status,
                last_seen_at=dev.last_seen_at,
                last_event_at=dev.last_event_at,
                last_payload=dev.last_payload,
                created_at=dev.created_at,
                updated_at=dev.updated_at,
            )
            for dev, loc in rows
        ]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_devices", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.post(
    "",
    response_model=DeviceCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a device (local mode: no operator login required)",
)
def create_device(
    payload: DeviceCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> DeviceCreateResponse:
    """Register a new device and return its API key once.

    Limitation: No operator authentication is enforced in local mode.
    """
    service = IngestionService(db, get_settings())
    req_id = request_id_var.get() or request.headers.get("X-Request-ID") or ""
    try:
        return service.register_device(payload, request_id=req_id)
    except LocationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DeviceAlreadyExistsError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during device registration", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
