"""Repository helpers for notifications and operator routing."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import Notification, Operator, OperatorLocation

_MYSQL_DUPLICATE_KEY_ERRNO = 1062


class NotificationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_active_operators_for_location(self, location_id: int) -> list[Operator]:
        stmt = (
            select(Operator)
            .join(OperatorLocation, OperatorLocation.operator_id == Operator.id)
            .where(
                OperatorLocation.location_id == location_id,
                Operator.is_active.is_(True),
            )
            .order_by(Operator.id.asc())
        )
        return list(self.session.scalars(stmt).all())

    def insert_notification_if_absent(self, notif: Notification) -> bool:
        savepoint = self.session.begin_nested()
        try:
            self.session.add(notif)
            self.session.flush()
            savepoint.commit()
            return True
        except IntegrityError as exc:
            savepoint.rollback()
            orig_args = getattr(exc.orig, "args", ())
            if orig_args and orig_args[0] == _MYSQL_DUPLICATE_KEY_ERRNO:
                return False
            raise

    def claim_next_due_notification(
        self, now: datetime, instance_id: str
    ) -> Notification | None:
        stmt = (
            select(Notification)
            .where(
                Notification.status.in_(("pending", "failed")),
                or_(Notification.next_retry_at.is_(None), Notification.next_retry_at <= now),
            )
            .order_by(Notification.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        notif = self.session.scalar(stmt)
        if notif is None:
            return None
        notif.status = "sending"
        notif.locked_at = now
        notif.locked_by = instance_id
        notif.updated_at = now
        self.session.flush()
        return notif

    def list_stuck_sending(self, stale_before: datetime) -> list[Notification]:
        stmt = (
            select(Notification)
            .where(
                Notification.status == "sending",
                Notification.locked_at.is_not(None),
                Notification.locked_at <= stale_before,
            )
            .with_for_update(skip_locked=True)
        )
        return list(self.session.scalars(stmt).all())

    def get_by_id(self, notification_id: int) -> Notification | None:
        return self.session.get(Notification, notification_id)

    def get_by_id_for_update(self, notification_id: int) -> Notification | None:
        stmt = (
            select(Notification)
            .where(Notification.id == notification_id)
            .with_for_update()
        )
        return self.session.scalar(stmt)

    def list_notifications(
        self,
        status: str | None = None,
        incident_id: int | None = None,
        limit: int = 100,
    ) -> list[Notification]:
        stmt = select(Notification).order_by(Notification.id.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(Notification.status == status)
        if incident_id is not None:
            stmt = stmt.where(Notification.incident_id == incident_id)
        return list(self.session.scalars(stmt).all())

    def atomic_retry(self, notification_id: int, now: datetime) -> int:
        stmt = (
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status.in_(("dead", "failed")),
            )
            .values(
                status="pending",
                attempt_count=0,
                next_retry_at=None,
                locked_at=None,
                locked_by=None,
                last_error=None,
                updated_at=now,
            )
        )
        return self.session.execute(stmt).rowcount
