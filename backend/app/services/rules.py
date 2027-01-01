"""Business logic for rule management and event-driven rule evaluation."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from backend.app.db.models import ActivityLog, ChangeFeed, Device, Event, Rule, utc_now
from backend.app.db.repositories.devices import DeviceRepository
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.rules import RuleRepository
from backend.app.schemas.incidents import RuleEvaluationItem
from backend.app.schemas.rules import RuleCreateRequest, RuleResponse, RuleUpdateRequest

logger = logging.getLogger(__name__)


class RuleError(Exception):
    """Base domain error for rule operations."""


class RuleNotFoundError(RuleError):
    """Referenced rule does not exist."""


class RuleValidationError(RuleError):
    """Rule configuration is invalid."""


@dataclass(frozen=True)
class EvaluationResult:
    matched: bool
    reason: str


def rule_matches_device(rule: Rule, device: Device) -> bool:
    """Return True if a rule's optional targeting filters match this device."""
    if rule.location_id is not None and rule.location_id != device.location_id:
        return False
    if rule.device_type is not None and rule.device_type != device.device_type:
        return False
    if rule.device_id is not None and rule.device_id != device.id:
        return False
    return True


def _compare_threshold(value: float, operator: str, threshold: float) -> bool:
    if operator == "gt":
        return value > threshold
    if operator == "gte":
        return value >= threshold
    if operator == "lt":
        return value < threshold
    if operator == "lte":
        return value <= threshold
    if operator == "eq":
        return value == threshold
    raise RuleValidationError(f"Unsupported threshold operator: {operator}")


def _op_symbol(operator: str) -> str:
    return {"gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "eq": "=="}.get(operator, operator)


def evaluate_event_against_rule(rule: Rule, event: Event) -> EvaluationResult:
    """Evaluate a threshold or event_type rule against one event."""
    if rule.rule_type == "threshold":
        metric_key = rule.metric_key or ""
        operator = rule.operator or ""
        threshold = rule.threshold_value
        payload: dict[str, Any] = event.payload if isinstance(event.payload, dict) else {}

        if metric_key not in payload:
            return EvaluationResult(
                matched=False,
                reason=f"Metric '{metric_key}' missing from event payload.",
            )
        raw_val = payload[metric_key]
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            return EvaluationResult(
                matched=False,
                reason=f"Metric '{metric_key}' value '{raw_val}' is not numeric.",
            )
        if threshold is None:
            return EvaluationResult(matched=False, reason="Rule threshold_value is not set.")

        matched = _compare_threshold(float(raw_val), operator, float(threshold))
        sym = _op_symbol(operator)
        if matched:
            return EvaluationResult(
                matched=True,
                reason=f"{metric_key}={raw_val} satisfied {sym} {threshold}.",
            )
        return EvaluationResult(
            matched=False,
            reason=f"{metric_key}={raw_val} did not satisfy {sym} {threshold}.",
        )

    if rule.rule_type == "event_type":
        expected = rule.event_type or ""
        if event.type == expected:
            return EvaluationResult(
                matched=True,
                reason=f"Event type '{event.type}' matched '{expected}'.",
            )
        return EvaluationResult(
            matched=False,
            reason=f"Event type '{event.type}' did not match '{expected}'.",
        )

    return EvaluationResult(
        matched=False,
        reason=f"Rule type '{rule.rule_type}' is not evaluated on incoming events.",
    )


class RuleService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.rule_repo = RuleRepository(session)
        self.device_repo = DeviceRepository(session)
        self.event_repo = EventRepository(session)

    def list_rules(
        self, enabled: bool | None = None, rule_type: str | None = None
    ) -> list[RuleResponse]:
        rules = self.rule_repo.list_rules(enabled=enabled, rule_type=rule_type)
        return [RuleResponse.model_validate(r) for r in rules]

    def list_evaluations(
        self,
        event_id: int | None = None,
        rule_id: int | None = None,
        device_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> list[RuleEvaluationItem]:
        rows = self.rule_repo.list_evaluations(
            event_id=event_id,
            rule_id=rule_id,
            device_id=device_id,
            outcome=outcome,
            limit=limit,
        )
        return [RuleEvaluationItem.model_validate(r) for r in rows]

    def get_rule(self, rule_id: int) -> RuleResponse:
        rule = self.rule_repo.get_by_id(rule_id)
        if rule is None:
            raise RuleNotFoundError(f"Rule {rule_id} not found")
        return RuleResponse.model_validate(rule)

    def create_rule(self, payload: RuleCreateRequest) -> RuleResponse:
        self._validate_targets(payload.device_id)
        now = utc_now()
        rule = Rule(
            name=payload.name,
            description=payload.description,
            rule_type=payload.rule_type,
            severity=payload.severity,
            enabled=payload.enabled,
            location_id=payload.location_id,
            device_type=payload.device_type,
            device_id=payload.device_id,
            metric_key=payload.metric_key,
            operator=payload.operator,
            threshold_value=payload.threshold_value,
            event_type=payload.event_type,
            offline_after_seconds=payload.offline_after_seconds,
            created_at=now,
            updated_at=now,
        )
        self.rule_repo.add_rule(rule)
        self._record_rule_change("rule.created", rule, f"Created rule '{rule.name}'.", now)
        self.session.commit()
        logger.info("Rule created", extra={"rule_id": rule.id, "rule_type": rule.rule_type})
        return RuleResponse.model_validate(rule)

    def update_rule(self, rule_id: int, payload: RuleUpdateRequest) -> RuleResponse:
        rule = self.rule_repo.get_by_id(rule_id)
        if rule is None:
            raise RuleNotFoundError(f"Rule {rule_id} not found")

        updates = payload.model_dump(exclude_unset=True)
        if "device_id" in updates:
            self._validate_targets(updates["device_id"])

        for field, value in updates.items():
            setattr(rule, field, value)

        self._validate_rule_consistency(rule)
        now = utc_now()
        rule.updated_at = now
        self._record_rule_change("rule.updated", rule, f"Updated rule '{rule.name}'.", now)
        self.session.commit()
        logger.info("Rule updated", extra={"rule_id": rule.id, "updated_fields": sorted(updates)})
        return RuleResponse.model_validate(rule)

    def set_rule_enabled(self, rule_id: int, enabled: bool) -> RuleResponse:
        rule = self.rule_repo.get_by_id(rule_id)
        if rule is None:
            raise RuleNotFoundError(f"Rule {rule_id} not found")

        now = utc_now()
        rule.enabled = enabled
        rule.updated_at = now
        action = "rule.enabled" if enabled else "rule.disabled"
        verb = "Enabled" if enabled else "Disabled"
        self._record_rule_change(action, rule, f"{verb} rule '{rule.name}'.", now)
        self.session.commit()
        logger.info(f"Rule {verb.lower()}", extra={"rule_id": rule.id})
        return RuleResponse.model_validate(rule)

    def _validate_targets(self, device_id: str | None) -> None:
        if device_id is not None and self.device_repo.get_device_by_id(device_id) is None:
            raise RuleValidationError(f"Target device '{device_id}' does not exist")

    def _validate_rule_consistency(self, rule: Rule) -> None:
        if rule.rule_type == "threshold":
            if not rule.metric_key or not rule.operator or rule.threshold_value is None:
                raise RuleValidationError(
                    "threshold rules require metric_key, operator, and threshold_value"
                )
        elif rule.rule_type == "event_type":
            if not rule.event_type:
                raise RuleValidationError("event_type rules require event_type")
        elif rule.rule_type == "offline":
            if rule.offline_after_seconds is None or rule.offline_after_seconds < 5:
                raise RuleValidationError("offline rules require offline_after_seconds >= 5")

    def _record_rule_change(self, action: str, rule: Rule, summary: str, now) -> None:
        self.event_repo.add_activity(
            ActivityLog(
                category="rule",
                action=action,
                entity_type="rule",
                entity_id=str(rule.id),
                device_id=rule.device_id,
                actor_type="operator",
                actor_id=None,
                summary=summary,
                details={
                    "rule_type": rule.rule_type,
                    "severity": rule.severity,
                    "enabled": rule.enabled,
                },
                created_at=now,
            )
        )
        self.event_repo.add_change(
            ChangeFeed(
                entity_type="rule",
                entity_id=str(rule.id),
                action=action.split(".")[-1],
                payload={
                    "id": rule.id,
                    "name": rule.name,
                    "rule_type": rule.rule_type,
                    "severity": rule.severity,
                    "enabled": rule.enabled,
                },
                created_at=now,
            )
        )
