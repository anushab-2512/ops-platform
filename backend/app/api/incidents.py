"""Incident listing, inspection, acknowledge, and resolve routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.db.session import get_db
from backend.app.schemas.incidents import (
    IncidentActionRequest,
    IncidentDetailResponse,
    IncidentResponse,
)
from backend.app.services.incidents import (
    IncidentConflictError,
    IncidentNotFoundError,
    IncidentService,
    OperatorNotFoundError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


@router.get("", response_model=list[IncidentResponse])
def list_incidents(
    status_filter: str | None = Query(default=None, alias="status"),
    device_id: str | None = Query(default=None),
    rule_id: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[IncidentResponse]:
    service = IncidentService(db, get_settings())
    try:
        return service.list_incidents(
            status=status_filter,
            device_id=device_id,
            rule_id=rule_id,
            severity=severity,
            limit=limit,
        )
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_incidents", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/{incident_id}", response_model=IncidentDetailResponse)
def get_incident(incident_id: int, db: Session = Depends(get_db)) -> IncidentDetailResponse:
    service = IncidentService(db, get_settings())
    try:
        return service.get_incident_detail(incident_id)
    except IncidentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during get_incident", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{incident_id}/acknowledge", response_model=IncidentResponse)
def acknowledge_incident(
    incident_id: int,
    payload: IncidentActionRequest = Body(default=IncidentActionRequest()),
    db: Session = Depends(get_db),
) -> IncidentResponse:
    service = IncidentService(db, get_settings())
    try:
        return service.acknowledge_incident(incident_id, operator_id=payload.operator_id)
    except (IncidentNotFoundError, OperatorNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during acknowledge", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{incident_id}/resolve", response_model=IncidentResponse)
def resolve_incident(
    incident_id: int,
    payload: IncidentActionRequest = Body(default=IncidentActionRequest()),
    db: Session = Depends(get_db),
) -> IncidentResponse:
    service = IncidentService(db, get_settings())
    try:
        return service.resolve_incident(incident_id, operator_id=payload.operator_id)
    except (IncidentNotFoundError, OperatorNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except IncidentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during resolve", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
