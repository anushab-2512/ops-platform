"""Repository helpers for incidents and incident_events."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import Event, Incident, IncidentEvent, Notification, Operator, RuleEvaluation

_MYSQL_DUPLICATE_KEY_ERRNO = 1062


class IncidentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(self, incident_id: int) -> Incident | None:
        return self.session.get(Incident, incident_id)

    def get_operator(self, operator_id: int) -> Operator | None:
        return self.session.get(Operator, operator_id)

    def get_active_by_open_key_for_update(self, open_key: str) -> Incident | None:
        stmt = select(Incident).where(Incident.open_key == open_key).with_for_update()
        return self.session.scalar(stmt)

    def get_earliest_resolved_covering(
        self, rule_id: int, device_id: str, occurred_at: datetime
    ) -> Incident | None:
        """Return the earliest non-historical resolved incident whose resolved_at >= occurred_at."""
        stmt = (
            select(Incident)
            .where(
                Incident.rule_id == rule_id,
                Incident.device_id == device_id,
                Incident.status == "resolved",
                Incident.resolved_at.is_not(None),
                Incident.resolved_at >= occurred_at,
                ~Incident.title.like("[Historical] %"),
            )
            .order_by(Incident.resolved_at.asc(), Incident.id.asc())
            .limit(1)
            .with_for_update()
        )
        return self.session.scalar(stmt)

    def get_historical_incident_for_update(
        self, rule_id: int, device_id: str
    ) -> Incident | None:
        """Return the shared historical resolved incident for (rule_id, device_id), if any."""
        stmt = (
            select(Incident)
            .where(
                Incident.rule_id == rule_id,
                Incident.device_id == device_id,
                Incident.status == "resolved",
                Incident.title.like("[Historical] %"),
            )
            .order_by(Incident.id.asc())
            .limit(1)
            .with_for_update()
        )
        return self.session.scalar(stmt)

    def try_insert_incident(self, incident: Incident) -> bool:
        """Insert an incident inside a savepoint.

        Returns True on insert, False when open_key already exists (errno 1062).
        """
        savepoint = self.session.begin_nested()
        try:
            self.session.add(incident)
            self.session.flush()
            savepoint.commit()
            return True
        except IntegrityError as exc:
            savepoint.rollback()
            orig_args = getattr(exc.orig, "args", ())
            if orig_args and orig_args[0] == _MYSQL_DUPLICATE_KEY_ERRNO:
                return False
            raise

    def link_event_if_absent(self, link: IncidentEvent) -> bool:
        savepoint = self.session.begin_nested()
        try:
            self.session.add(link)
            self.session.flush()
            savepoint.commit()
            return True
        except IntegrityError as exc:
            savepoint.rollback()
            orig_args = getattr(exc.orig, "args", ())
            if orig_args and orig_args[0] == _MYSQL_DUPLICATE_KEY_ERRNO:
                return False
            raise

    def list_incidents(
        self,
        status: str | None = None,
        device_id: str | None = None,
        rule_id: int | None = None,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[Incident]:
        stmt = select(Incident).order_by(Incident.opened_at.desc(), Incident.id.desc())
        if status is not None:
            stmt = stmt.where(Incident.status == status)
        if device_id is not None:
            stmt = stmt.where(Incident.device_id == device_id)
        if rule_id is not None:
            stmt = stmt.where(Incident.rule_id == rule_id)
        if severity is not None:
            stmt = stmt.where(Incident.severity == severity)
        stmt = stmt.limit(limit)
        return list(self.session.scalars(stmt).all())

    def get_linked_events(self, incident_id: int) -> list[tuple[Event, IncidentEvent]]:
        stmt = (
            select(Event, IncidentEvent)
            .join(IncidentEvent, IncidentEvent.event_id == Event.id)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(Event.occurred_at.asc(), Event.id.asc())
        )
        return list(self.session.execute(stmt).all())

    def get_evaluations_for_incident(self, incident_id: int) -> list[RuleEvaluation]:
        stmt = (
            select(RuleEvaluation)
            .where(RuleEvaluation.incident_id == incident_id)
            .order_by(RuleEvaluation.evaluated_at.desc(), RuleEvaluation.id.desc())
        )
        return list(self.session.scalars(stmt).all())

    def get_notifications_for_incident(
        self, incident_id: int
    ) -> list[tuple[Notification, Operator]]:
        stmt = (
            select(Notification, Operator)
            .join(Operator, Operator.id == Notification.operator_id)
            .where(Notification.incident_id == incident_id)
            .order_by(Notification.id.asc())
        )
        return list(self.session.execute(stmt).all())

    def atomic_acknowledge(
        self, incident_id: int, operator_id: int | None, now: datetime
    ) -> int:
        stmt = (
            update(Incident)
            .where(Incident.id == incident_id, Incident.status == "open")
            .values(
                status="acknowledged",
                acknowledged_at=now,
                acknowledged_by=operator_id,
                updated_at=now,
            )
        )
        result = self.session.execute(stmt)
        return result.rowcount

    def atomic_resolve(
        self, incident_id: int, operator_id: int | None, now: datetime
    ) -> int:
        stmt = (
            update(Incident)
            .where(
                Incident.id == incident_id,
                Incident.status.in_(("open", "acknowledged")),
            )
            .values(
                status="resolved",
                open_key=None,
                resolved_at=now,
                resolved_by=operator_id,
                updated_at=now,
            )
        )
        result = self.session.execute(stmt)
        return result.rowcount
