"""Pydantic schemas for rules and rule evaluations."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RuleType = Literal["threshold", "event_type", "offline"]
Severity = Literal["low", "medium", "high", "critical"]
ThresholdOp = Literal["gt", "gte", "lt", "lte", "eq"]


class RuleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=500)
    rule_type: RuleType
    severity: Severity = "medium"
    enabled: bool = True

    # Optional targeting filters (NULL = match all).
    location_id: int | None = Field(default=None, ge=1)
    device_type: str | None = Field(default=None, min_length=1, max_length=64)
    device_id: str | None = Field(default=None, min_length=1, max_length=64)

    # Condition fields based on rule_type.
    metric_key: str | None = Field(default=None, min_length=1, max_length=64)
    operator: ThresholdOp | None = None
    threshold_value: float | None = None
    event_type: str | None = Field(default=None, min_length=1, max_length=64)
    offline_after_seconds: int | None = Field(default=None, ge=5)

    @model_validator(mode="after")
    def _validate_condition_fields(self) -> "RuleCreateRequest":
        if self.rule_type == "threshold":
            if not self.metric_key or self.operator is None or self.threshold_value is None:
                raise ValueError(
                    "threshold rules require metric_key, operator, and threshold_value"
                )
        elif self.rule_type == "event_type":
            if not self.event_type:
                raise ValueError("event_type rules require event_type")
        elif self.rule_type == "offline":
            if self.offline_after_seconds is None:
                raise ValueError("offline rules require offline_after_seconds")
        return self


class RuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=500)
    severity: Severity | None = None
    enabled: bool | None = None
    location_id: int | None = Field(default=None, ge=1)
    device_type: str | None = Field(default=None, min_length=1, max_length=64)
    device_id: str | None = Field(default=None, min_length=1, max_length=64)
    metric_key: str | None = Field(default=None, min_length=1, max_length=64)
    operator: ThresholdOp | None = None
    threshold_value: float | None = None
    event_type: str | None = Field(default=None, min_length=1, max_length=64)
    offline_after_seconds: int | None = Field(default=None, ge=5)


class RuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    rule_type: str
    severity: str
    enabled: bool
    location_id: int | None
    device_type: str | None
    device_id: str | None
    metric_key: str | None
    operator: str | None
    threshold_value: float | None
    event_type: str | None
    offline_after_seconds: int | None
    created_at: datetime
    updated_at: datetime
