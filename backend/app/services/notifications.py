"""Notification outbox helpers for location-based operator routing."""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Incident,
    Location,
    Notification,
    Rule,
    utc_now,
)
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.notifications import NotificationRepository
from backend.app.schemas.notifications import NotificationResponse

logger = logging.getLogger(__name__)


class NotificationNotFoundError(Exception):
    """Notification record does not exist."""


class NotificationConflictError(Exception):
    """Notification cannot be retried in its current status."""


def enqueue_incident_notifications(
    session: Session,
    incident: Incident,
    device: Device,
    rule: Rule,
    now: datetime,
) -> int:
    """Enqueue outbox notifications inside the caller's incident transaction.

    Routes alerts to active operators assigned to device.location_id.
    If no operator is assigned, logs a clear warning and writes activity_log.
    """
    notif_repo = NotificationRepository(session)
    event_repo = EventRepository(session)
    operators = notif_repo.list_active_operators_for_location(device.location_id)

    if not operators:
        loc = session.get(Location, device.location_id)
        loc_code = loc.code if loc is not None else str(device.location_id)
        logger.warning(
            "No operators assigned to location; skipping notifications",
            extra={
                "device_id": device.id,
                "incident_id": incident.id,
                "location_id": device.location_id,
                "location_code": loc_code,
            },
        )
        event_repo.add_activity(
            ActivityLog(
                category="notification",
                action="notification.no_operator",
                entity_type="incident",
                entity_id=str(incident.id),
                device_id=device.id,
                actor_type="system",
                actor_id="outbox",
                summary=(
                    f"No operator assigned to location '{loc_code}' to notify for "
                    f"incident #{incident.id}."
                ),
                details={"location_id": device.location_id, "location_code": loc_code},
                created_at=now,
            )
        )
        return 0

    created = 0
    for op in operators:
        idempotency_key = f"incident:{incident.id}:operator:{op.id}"
        payload = {
            "incident_id": incident.id,
            "rule_id": rule.id,
            "rule_name": rule.name,
            "rule_type": rule.rule_type,
            "device_id": device.id,
            "location_id": device.location_id,
            "operator_id": op.id,
            "operator_email": op.email,
            "severity": incident.severity,
            "title": incident.title,
            "summary": incident.summary,
            "opened_at": incident.opened_at.isoformat() if incident.opened_at else now.isoformat(),
        }
        notif = Notification(
            incident_id=incident.id,
            operator_id=op.id,
            idempotency_key=idempotency_key,
            channel="webhook",
            destination=op.webhook_target or op.email,
            payload=payload,
            status="pending",
            attempt_count=0,
            created_at=now,
            updated_at=now,
        )
        if notif_repo.insert_notification_if_absent(notif):
            created += 1
            event_repo.add_change(
                ChangeFeed(
                    entity_type="notification",
                    entity_id=str(notif.id),
                    action="queued",
                    payload={
                        "id": notif.id,
                        "incident_id": incident.id,
                        "operator_id": op.id,
                        "status": "pending",
                    },
                    created_at=now,
                )
            )
    return created


class NotificationService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.repo = NotificationRepository(session)
        self.event_repo = EventRepository(session)

    def list_notifications(
        self,
        status: str | None = None,
        incident_id: int | None = None,
        limit: int = 100,
    ) -> list[NotificationResponse]:
        rows = self.repo.list_notifications(status=status, incident_id=incident_id, limit=limit)
        return [NotificationResponse.model_validate(r) for r in rows]

    def retry_notification(self, notification_id: int) -> NotificationResponse:
        now = utc_now()
        updated = self.repo.atomic_retry(notification_id, now)
        if updated == 0:
            existing = self.repo.get_by_id(notification_id)
            if existing is None:
                raise NotificationNotFoundError(f"Notification {notification_id} not found")
            raise NotificationConflictError(
                f"Notification #{notification_id} is in status '{existing.status}', not 'dead' or 'failed'"
            )

        notif = self.repo.get_by_id(notification_id)
        assert notif is not None
        self.event_repo.add_activity(
            ActivityLog(
                category="notification",
                action="notification.retried",
                entity_type="notification",
                entity_id=str(notif.id),
                device_id=None,
                actor_type="operator",
                actor_id=None,
                summary=f"Manually queued notification #{notif.id} for retry.",
                details={"incident_id": notif.incident_id, "operator_id": notif.operator_id},
                created_at=now,
            )
        )
        self.event_repo.add_change(
            ChangeFeed(
                entity_type="notification",
                entity_id=str(notif.id),
                action="retried",
                payload={"id": notif.id, "incident_id": notif.incident_id, "status": "pending"},
                created_at=now,
            )
        )
        self.session.commit()
        return NotificationResponse.model_validate(notif)
