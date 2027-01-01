"""Pydantic schemas for device registration and batch event ingestion."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DeviceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    name: str = Field(..., min_length=1, max_length=128)
    location_code: str = Field(..., min_length=1, max_length=64)
    device_type: str = Field(..., min_length=1, max_length=64)


class DeviceCreateResponse(BaseModel):
    id: str
    name: str
    location_id: int
    location_code: str
    device_type: str
    status: str
    api_key: str
    created_at: datetime


class DeviceListItem(BaseModel):
    id: str
    name: str
    location_id: int
    location_code: str
    location_name: str
    device_type: str
    status: str
    last_seen_at: datetime | None
    last_event_at: datetime | None
    last_payload: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class RecentEventItem(BaseModel):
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
    processed_at: datetime | None


class RejectedEventItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: str | None
    event_id: str | None
    raw_payload: dict[str, Any] | list[Any] | None
    raw_body: str | None
    is_truncated: bool
    reason: str
    request_id: str | None
    received_at: datetime


class EventResultItem(BaseModel):
    index: int
    event_id: str | None = None
    status: Literal["accepted", "duplicate", "rejected"]
    reason: str | None = None


class EventBatchResponse(BaseModel):
    request_id: str
    received_at: datetime
    accepted: int
    duplicate: int
    rejected: int
    results: list[EventResultItem]


class ValidatedEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(..., min_length=1, max_length=36)
    device_id: str = Field(..., min_length=1, max_length=64)
    type: str = Field(..., min_length=1, max_length=64)
    occurred_at: datetime
    payload: dict[str, Any]

    @field_validator("event_id")
    @classmethod
    def _validate_uuid(cls, value: str) -> str:
        import uuid

        parsed = uuid.UUID(value)
        return str(parsed)

    @field_validator("occurred_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset (e.g., Z or +00:00)")
        return value
