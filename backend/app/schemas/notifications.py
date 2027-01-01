"""Pydantic schemas for notification outbox inspection and retry."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    incident_id: int
    operator_id: int
    idempotency_key: str
    channel: str
    destination: str
    payload: dict[str, Any]
    status: str
    attempt_count: int
    next_retry_at: datetime | None
    locked_at: datetime | None
    locked_by: str | None
    last_error: str | None
    sent_at: datetime | None
    created_at: datetime
    updated_at: datetime
