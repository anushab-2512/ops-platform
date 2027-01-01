"""Business logic for incident deduplication, late events, and safe state transitions."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Incident,
    IncidentEvent,
    Rule,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.incidents import IncidentRepository
from backend.app.db.repositories.rules import RuleRepository
from backend.app.services.notifications import enqueue_incident_notifications
from backend.app.schemas.incidents import (
    IncidentDetailResponse,
    IncidentNotificationItem,
    IncidentResponse,
    LinkedEventItem,
    RuleEvaluationItem,
)

logger = logging.getLogger(__name__)


class IncidentError(Exception):
    """Base domain error for incidents."""


class IncidentNotFoundError(IncidentError):
    """Incident does not exist."""


class IncidentConflictError(IncidentError):
    """Requested state transition conflicts with current incident state."""


class OperatorNotFoundError(IncidentError):
    """Specified operator_id does not exist."""


def make_open_key(rule_id: int, device_id: str) -> str:
    return f"{rule_id}:{device_id}"


class IncidentService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.incident_repo = IncidentRepository(session)
        self.rule_repo = RuleRepository(session)
        self.event_repo = EventRepository(session)

    def handle_matched_event(
        self,
        rule: Rule,
        device: Device,
        event: Event,
        match_reason: str,
        now: datetime,
    ) -> tuple[Incident, str]:
        """Apply incident deduplication and late-event rules inside the caller's tx.

        Returns (incident, outcome) where outcome is 'matched' or 'suppressed'.
        """
        # 1. Check whether this event occurred before an already-resolved incident ended.
        resolved_inc = self.incident_repo.get_earliest_resolved_covering(
            rule_id=rule.id,
            device_id=device.id,
            occurred_at=event.occurred_at,
        )
        if resolved_inc is not None:
            anchor = resolved_inc.first_event_at or resolved_inc.opened_at
            window_start = anchor - timedelta(seconds=self.settings.late_event_window_seconds)
            if event.occurred_at >= window_start:
                # Within late-event window: attach to earliest matching resolved incident.
                linked = self.incident_repo.link_event_if_absent(
                    IncidentEvent(
                        incident_id=resolved_inc.id,
                        event_id=event.id,
                        link_reason="late_event",
                        linked_at=now,
                    )
                )
                if linked:
                    resolved_inc.occurrence_count += 1
                if (
                    resolved_inc.first_event_at is None
                    or event.occurred_at < resolved_inc.first_event_at
                ):
                    resolved_inc.first_event_at = event.occurred_at
                if (
                    resolved_inc.last_event_at is None
                    or event.occurred_at > resolved_inc.last_event_at
                ):
                    resolved_inc.last_event_at = event.occurred_at
                resolved_inc.updated_at = now

                self.event_repo.add_change(
                    ChangeFeed(
                        entity_type="incident",
                        entity_id=str(resolved_inc.id),
                        action="updated",
                        payload=self._incident_change_payload(resolved_inc),
                        created_at=now,
                    )
                )
                reason = (
                    f"Late event attached to resolved incident #{resolved_inc.id} "
                    f"({match_reason})"
                )
                self.rule_repo.add_evaluation(
                    RuleEvaluation(
                        event_id=event.id,
                        rule_id=rule.id,
                        device_id=device.id,
                        incident_id=resolved_inc.id,
                        outcome="suppressed",
                        reason=reason[:500],
                        evaluated_at=now,
                    )
                )
                return resolved_inc, "suppressed"

            # Well before first_event_at: group all such old events into one shared
            # already-resolved historical incident per (rule_id, device_id).
            # Holding the FOR UPDATE lock on resolved_inc serializes concurrent workers here.
            existing_hist = self.incident_repo.get_historical_incident_for_update(
                rule_id=rule.id,
                device_id=device.id,
            )
            if existing_hist is not None:
                linked = self.incident_repo.link_event_if_absent(
                    IncidentEvent(
                        incident_id=existing_hist.id,
                        event_id=event.id,
                        link_reason="late_event",
                        linked_at=now,
                    )
                )
                if linked:
                    existing_hist.occurrence_count += 1
                if (
                    existing_hist.first_event_at is None
                    or event.occurred_at < existing_hist.first_event_at
                ):
                    existing_hist.first_event_at = event.occurred_at
                if (
                    existing_hist.last_event_at is None
                    or event.occurred_at > existing_hist.last_event_at
                ):
                    existing_hist.last_event_at = event.occurred_at
                if (
                    existing_hist.resolved_at is None
                    or event.occurred_at > existing_hist.resolved_at
                ):
                    existing_hist.resolved_at = event.occurred_at
                existing_hist.updated_at = now

                self.event_repo.add_change(
                    ChangeFeed(
                        entity_type="incident",
                        entity_id=str(existing_hist.id),
                        action="updated",
                        payload=self._incident_change_payload(existing_hist),
                        created_at=now,
                    )
                )
                reason = (
                    f"Historical late event attached to shared historical incident "
                    f"#{existing_hist.id} ({match_reason})"
                )
                self.rule_repo.add_evaluation(
                    RuleEvaluation(
                        event_id=event.id,
                        rule_id=rule.id,
                        device_id=device.id,
                        incident_id=existing_hist.id,
                        outcome="suppressed",
                        reason=reason[:500],
                        evaluated_at=now,
                    )
                )
                return existing_hist, "suppressed"

            hist_inc = Incident(
                rule_id=rule.id,
                device_id=device.id,
                status="resolved",
                severity=rule.severity,
                title=f"[Historical] {rule.name} on {device.id}",
                summary=(
                    f"Late event arrived outside window of incident #{resolved_inc.id}: "
                    f"{match_reason}"
                )[:500],
                open_key=None,
                occurrence_count=1,
                first_event_at=event.occurred_at,
                last_event_at=event.occurred_at,
                opened_at=now,
                resolved_at=event.occurred_at,
                updated_at=now,
            )
            self.session.add(hist_inc)
            self.session.flush()
            self.incident_repo.link_event_if_absent(
                IncidentEvent(
                    incident_id=hist_inc.id,
                    event_id=event.id,
                    link_reason="late_event",
                    linked_at=now,
                )
            )
            self.event_repo.add_activity(
                ActivityLog(
                    category="incident",
                    action="incident.historical_recorded",
                    entity_type="incident",
                    entity_id=str(hist_inc.id),
                    device_id=device.id,
                    actor_type="system",
                    actor_id="processor",
                    summary=(
                        f"Recorded historical resolved incident #{hist_inc.id} for rule "
                        f"'{rule.name}' on '{device.id}'."
                    )[:500],
                    details={
                        "rule_id": rule.id,
                        "event_id": event.event_id,
                        "prior_incident_id": resolved_inc.id,
                        "occurred_at": event.occurred_at.isoformat(),
                    },
                    created_at=now,
                )
            )
            self.event_repo.add_change(
                ChangeFeed(
                    entity_type="incident",
                    entity_id=str(hist_inc.id),
                    action="created",
                    payload=self._incident_change_payload(hist_inc),
                    created_at=now,
                )
            )
            reason = (
                f"Historical late event recorded as resolved incident #{hist_inc.id} "
                f"(outside window of #{resolved_inc.id}: {match_reason})"
            )
            self.rule_repo.add_evaluation(
                RuleEvaluation(
                    event_id=event.id,
                    rule_id=rule.id,
                    device_id=device.id,
                    incident_id=hist_inc.id,
                    outcome="matched",
                    reason=reason[:500],
                    evaluated_at=now,
                )
            )
            return hist_inc, "matched"

        # 2. Check for an existing unresolved incident (open or acknowledged).
        open_key = make_open_key(rule.id, device.id)
        active = self.incident_repo.get_active_by_open_key_for_update(open_key)
        if active is not None:
            return self._attach_repeat_event(active, rule, device, event, match_reason, now)

        # 3. Try to open a new incident; handle concurrent open_key race via savepoint.
        new_inc = Incident(
            rule_id=rule.id,
            device_id=device.id,
            status="open",
            severity=rule.severity,
            title=f"{rule.name} on {device.id}",
            summary=match_reason[:500],
            open_key=open_key,
            occurrence_count=1,
            first_event_at=event.occurred_at,
            last_event_at=event.occurred_at,
            opened_at=now,
            updated_at=now,
        )
        inserted = self.incident_repo.try_insert_incident(new_inc)
        if not inserted:
            raced = self.incident_repo.get_active_by_open_key_for_update(open_key)
            if raced is None:
                raise RuntimeError(f"Failed to insert or reload active incident for {open_key}")
            return self._attach_repeat_event(raced, rule, device, event, match_reason, now)

        self.incident_repo.link_event_if_absent(
            IncidentEvent(
                incident_id=new_inc.id,
                event_id=event.id,
                link_reason="opened",
                linked_at=now,
            )
        )
        enqueue_incident_notifications(
            session=self.session,
            incident=new_inc,
            device=device,
            rule=rule,
            now=now,
        )
        self.event_repo.add_activity(
            ActivityLog(
                category="incident",
                action="incident.opened",
                entity_type="incident",
                entity_id=str(new_inc.id),
                device_id=device.id,
                actor_type="system",
                actor_id="processor",
                summary=f"Opened {rule.severity} incident #{new_inc.id}: {rule.name} on '{device.id}'.",
                details={"rule_id": rule.id, "event_id": event.event_id, "reason": match_reason},
                created_at=now,
            )
        )
        self.event_repo.add_change(
            ChangeFeed(
                entity_type="incident",
                entity_id=str(new_inc.id),
                action="created",
                payload=self._incident_change_payload(new_inc),
                created_at=now,
            )
        )
        self.rule_repo.add_evaluation(
            RuleEvaluation(
                event_id=event.id,
                rule_id=rule.id,
                device_id=device.id,
                incident_id=new_inc.id,
                outcome="matched",
                reason=match_reason[:500],
                evaluated_at=now,
            )
        )
        return new_inc, "matched"

    def _attach_repeat_event(
        self,
        active: Incident,
        rule: Rule,
        device: Device,
        event: Event,
        match_reason: str,
        now: datetime,
    ) -> tuple[Incident, str]:
        linked = self.incident_repo.link_event_if_absent(
            IncidentEvent(
                incident_id=active.id,
                event_id=event.id,
                link_reason="repeat",
                linked_at=now,
            )
        )
        if linked:
            active.occurrence_count += 1
        if active.first_event_at is None or event.occurred_at < active.first_event_at:
            active.first_event_at = event.occurred_at
        if active.last_event_at is None or event.occurred_at > active.last_event_at:
            active.last_event_at = event.occurred_at
        active.updated_at = now

        self.event_repo.add_change(
            ChangeFeed(
                entity_type="incident",
                entity_id=str(active.id),
                action="updated",
                payload=self._incident_change_payload(active),
                created_at=now,
            )
        )
        reason = f"Suppressed into active incident #{active.id} ({match_reason})"
        self.rule_repo.add_evaluation(
            RuleEvaluation(
                event_id=event.id,
                rule_id=rule.id,
                device_id=device.id,
                incident_id=active.id,
                outcome="suppressed",
                reason=reason[:500],
                evaluated_at=now,
            )
        )
        return active, "suppressed"

    def list_incidents(
        self,
        status: str | None = None,
        device_id: str | None = None,
        rule_id: int | None = None,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[IncidentResponse]:
        rows = self.incident_repo.list_incidents(
            status=status,
            device_id=device_id,
            rule_id=rule_id,
            severity=severity,
            limit=limit,
        )
        return [IncidentResponse.model_validate(r) for r in rows]

    def get_incident_detail(self, incident_id: int) -> IncidentDetailResponse:
        incident = self.incident_repo.get_by_id(incident_id)
        if incident is None:
            raise IncidentNotFoundError(f"Incident {incident_id} not found")

        linked_rows = self.incident_repo.get_linked_events(incident_id)
        eval_rows = self.incident_repo.get_evaluations_for_incident(incident_id)
        notif_rows = self.incident_repo.get_notifications_for_incident(incident_id)
        base = IncidentResponse.model_validate(incident)
        return IncidentDetailResponse(
            **base.model_dump(),
            events=[
                LinkedEventItem(
                    id=evt.id,
                    event_id=evt.event_id,
                    device_id=evt.device_id,
                    type=evt.type,
                    occurred_at=evt.occurred_at,
                    received_at=evt.received_at,
                    payload=evt.payload,
                    link_reason=link.link_reason,
                    linked_at=link.linked_at,
                )
                for evt, link in linked_rows
            ],
            evaluations=[RuleEvaluationItem.model_validate(ev) for ev in eval_rows],
            notifications=[
                IncidentNotificationItem(
                    id=n.id,
                    operator_id=n.operator_id,
                    operator_name=op.name,
                    destination=n.destination,
                    status=n.status,
                    attempt_count=n.attempt_count,
                    sent_at=n.sent_at,
                    last_error=n.last_error,
                )
                for n, op in notif_rows
            ],
        )

    def acknowledge_incident(
        self, incident_id: int, operator_id: int | None
    ) -> IncidentResponse:
        self._validate_operator(operator_id)
        now = utc_now()
        updated = self.incident_repo.atomic_acknowledge(incident_id, operator_id, now)
        if updated == 0:
            existing = self.incident_repo.get_by_id(incident_id)
            if existing is None:
                raise IncidentNotFoundError(f"Incident {incident_id} not found")
            raise IncidentConflictError(
                f"Cannot acknowledge incident #{incident_id} in status '{existing.status}'"
            )

        incident = self.incident_repo.get_by_id(incident_id)
        assert incident is not None
        self.event_repo.add_activity(
            ActivityLog(
                category="incident",
                action="incident.acknowledged",
                entity_type="incident",
                entity_id=str(incident.id),
                device_id=incident.device_id,
                actor_type="operator",
                actor_id=str(operator_id) if operator_id is not None else None,
                summary=f"Acknowledged incident #{incident.id}.",
                details={"operator_id": operator_id},
                created_at=now,
            )
        )
        self.event_repo.add_change(
            ChangeFeed(
                entity_type="incident",
                entity_id=str(incident.id),
                action="acknowledged",
                payload=self._incident_change_payload(incident),
                created_at=now,
            )
        )
        self.session.commit()
        logger.info(
            "Incident acknowledged",
            extra={"incident_id": incident.id, "operator_id": operator_id},
        )
        return IncidentResponse.model_validate(incident)

    def resolve_incident(
        self, incident_id: int, operator_id: int | None
    ) -> IncidentResponse:
        self._validate_operator(operator_id)
        now = utc_now()
        updated = self.incident_repo.atomic_resolve(incident_id, operator_id, now)
        if updated == 0:
            existing = self.incident_repo.get_by_id(incident_id)
            if existing is None:
                raise IncidentNotFoundError(f"Incident {incident_id} not found")
            raise IncidentConflictError(
                f"Incident #{incident_id} is already resolved"
            )

        incident = self.incident_repo.get_by_id(incident_id)
        assert incident is not None
        self.event_repo.add_activity(
            ActivityLog(
                category="incident",
                action="incident.resolved",
                entity_type="incident",
                entity_id=str(incident.id),
                device_id=incident.device_id,
                actor_type="operator",
                actor_id=str(operator_id) if operator_id is not None else None,
                summary=f"Resolved incident #{incident.id}.",
                details={"operator_id": operator_id},
                created_at=now,
            )
        )
        self.event_repo.add_change(
            ChangeFeed(
                entity_type="incident",
                entity_id=str(incident.id),
                action="resolved",
                payload=self._incident_change_payload(incident),
                created_at=now,
            )
        )
        self.session.commit()
        logger.info(
            "Incident resolved",
            extra={"incident_id": incident.id, "operator_id": operator_id},
        )
        return IncidentResponse.model_validate(incident)

    def _validate_operator(self, operator_id: int | None) -> None:
        if operator_id is not None and self.incident_repo.get_operator(operator_id) is None:
            raise OperatorNotFoundError(f"Operator {operator_id} not found")

    @staticmethod
    def _incident_change_payload(incident: Incident) -> dict:
        return {
            "id": incident.id,
            "rule_id": incident.rule_id,
            "device_id": incident.device_id,
            "status": incident.status,
            "severity": incident.severity,
            "title": incident.title,
            "occurrence_count": incident.occurrence_count,
            "opened_at": incident.opened_at.isoformat() if incident.opened_at else None,
            "acknowledged_at": (
                incident.acknowledged_at.isoformat() if incident.acknowledged_at else None
            ),
            "resolved_at": incident.resolved_at.isoformat() if incident.resolved_at else None,
        }
