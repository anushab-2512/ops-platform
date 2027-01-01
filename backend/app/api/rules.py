"""Rule management routes (create, list, get, edit, disable, enable)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.db.session import get_db
from backend.app.schemas.incidents import RuleEvaluationItem
from backend.app.schemas.rules import RuleCreateRequest, RuleResponse, RuleUpdateRequest
from backend.app.services.rules import RuleNotFoundError, RuleService, RuleValidationError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/rules", tags=["rules"])


@router.post("", response_model=RuleResponse, status_code=status.HTTP_201_CREATED)
def create_rule(payload: RuleCreateRequest, db: Session = Depends(get_db)) -> RuleResponse:
    service = RuleService(db)
    try:
        return service.create_rule(payload)
    except RuleValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during create_rule", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("", response_model=list[RuleResponse])
def list_rules(
    enabled: bool | None = Query(default=None),
    rule_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[RuleResponse]:
    service = RuleService(db)
    try:
        return service.list_rules(enabled=enabled, rule_type=rule_type)
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_rules", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/evaluations", response_model=list[RuleEvaluationItem])
def list_rule_evaluations(
    event_id: int | None = Query(default=None),
    rule_id: int | None = Query(default=None),
    device_id: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[RuleEvaluationItem]:
    service = RuleService(db)
    try:
        return service.list_evaluations(
            event_id=event_id,
            rule_id=rule_id,
            device_id=device_id,
            outcome=outcome,
            limit=limit,
        )
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_rule_evaluations", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/{rule_id}", response_model=RuleResponse)
def get_rule(rule_id: int, db: Session = Depends(get_db)) -> RuleResponse:
    service = RuleService(db)
    try:
        return service.get_rule(rule_id)
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during get_rule", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.patch("/{rule_id}", response_model=RuleResponse)
def update_rule(
    rule_id: int,
    payload: RuleUpdateRequest,
    db: Session = Depends(get_db),
) -> RuleResponse:
    service = RuleService(db)
    try:
        return service.update_rule(rule_id, payload)
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RuleValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during update_rule", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{rule_id}/disable", response_model=RuleResponse)
def disable_rule(rule_id: int, db: Session = Depends(get_db)) -> RuleResponse:
    service = RuleService(db)
    try:
        return service.set_rule_enabled(rule_id, enabled=False)
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during disable_rule", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.post("/{rule_id}/enable", response_model=RuleResponse)
def enable_rule(rule_id: int, db: Session = Depends(get_db)) -> RuleResponse:
    service = RuleService(db)
    try:
        return service.set_rule_enabled(rule_id, enabled=True)
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("Database unavailable during enable_rule", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
