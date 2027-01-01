"""Repository helpers for events, rejected events, activity log, and change feed."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import ActivityLog, ChangeFeed, Event, RejectedEvent

_MYSQL_DUPLICATE_KEY_ERRNO = 1062


class EventRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def count_pending_events(self) -> int:
        stmt = select(func.count()).select_from(Event).where(Event.status == "pending")
        return int(self.session.scalar(stmt) or 0)

    def claim_next_pending_event(self, now: datetime) -> Event | None:
        """Lock and return the next eligible pending event using SKIP LOCKED."""
        stmt = (
            select(Event)
            .where(
                Event.status == "pending",
                or_(Event.next_retry_at.is_(None), Event.next_retry_at <= now),
            )
            .order_by(Event.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return self.session.scalar(stmt)

    def get_event_by_pk_for_update(self, event_pk: int) -> Event | None:
        stmt = select(Event).where(Event.id == event_pk).with_for_update()
        return self.session.scalar(stmt)

    def list_dead_events(self, limit: int = 100) -> list[Event]:
        stmt = (
            select(Event)
            .where(Event.status == "dead")
            .order_by(Event.id.desc())
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all())

    def atomic_retry_dead_event(self, event_pk: int) -> int:
        stmt = (
            update(Event)
            .where(Event.id == event_pk, Event.status == "dead")
            .values(
                status="pending",
                attempt_count=0,
                next_retry_at=None,
                last_error=None,
            )
        )
        result = self.session.execute(stmt)
        return result.rowcount

    def get_by_pk(self, event_pk: int) -> Event | None:
        return self.session.get(Event, event_pk)

    def list_recent_events(
        self,
        limit: int = 100,
        device_id: str | None = None,
        status: str | None = None,
    ) -> list[Event]:
        stmt = select(Event).order_by(Event.id.desc()).limit(limit)
        if device_id is not None:
            stmt = stmt.where(Event.device_id == device_id)
        if status is not None:
            stmt = stmt.where(Event.status == status)
        return list(self.session.scalars(stmt).all())

    def list_rejected_events(
        self,
        limit: int = 100,
        device_id: str | None = None,
    ) -> list[RejectedEvent]:
        stmt = select(RejectedEvent).order_by(RejectedEvent.id.desc()).limit(limit)
        if device_id is not None:
            stmt = stmt.where(RejectedEvent.device_id == device_id)
        return list(self.session.scalars(stmt).all())

    def insert_event_or_duplicate(self, event: Event) -> bool:
        """Insert one event using a savepoint.

        Returns True when inserted, False when rejected by UNIQUE(device_id, event_id).
        """
        savepoint = self.session.begin_nested()
        try:
            self.session.add(event)
            self.session.flush()
            savepoint.commit()
            return True
        except IntegrityError as exc:
            savepoint.rollback()
            orig_args = getattr(exc.orig, "args", ())
            if orig_args and orig_args[0] == _MYSQL_DUPLICATE_KEY_ERRNO:
                return False
            raise

    def add_rejected_event(self, rejected: RejectedEvent) -> RejectedEvent:
        self.session.add(rejected)
        self.session.flush()
        return rejected

    def add_activity(self, entry: ActivityLog) -> ActivityLog:
        self.session.add(entry)
        self.session.flush()
        return entry

    def add_change(self, entry: ChangeFeed) -> ChangeFeed:
        self.session.add(entry)
        self.session.flush()
        return entry
