"""Pydantic schemas for incidents, linked events, rule evaluations, and dead events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class IncidentActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator_id: int | None = Field(default=None, ge=1)


class IncidentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rule_id: int
    device_id: str
    status: str
    severity: str
    title: str
    summary: str
    occurrence_count: int
    first_event_at: datetime | None
    last_event_at: datetime | None
    silence_started_at: datetime | None
    opened_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by: int | None
    resolved_at: datetime | None
    resolved_by: int | None
    recovered_at: datetime | None
    updated_at: datetime


class LinkedEventItem(BaseModel):
    id: int
    event_id: str
    device_id: str
    type: str
    occurred_at: datetime
    received_at: datetime
    payload: dict[str, Any]
    link_reason: str
    linked_at: datetime


class RuleEvaluationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int | None
    rule_id: int
    device_id: str
    incident_id: int | None
    outcome: str
    reason: str
    evaluated_at: datetime


class IncidentNotificationItem(BaseModel):
    id: int
    operator_id: int
    operator_name: str
    destination: str
    status: str
    attempt_count: int
    sent_at: datetime | None
    last_error: str | None


class IncidentDetailResponse(IncidentResponse):
    events: list[LinkedEventItem]
    evaluations: list[RuleEvaluationItem]
    notifications: list[IncidentNotificationItem]


class DeadEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: str
    device_id: str
    type: str
    occurred_at: datetime
    received_at: datetime
    payload: dict[str, Any]
    status: str
    attempt_count: int
    last_error: str | None
    request_id: str | None
