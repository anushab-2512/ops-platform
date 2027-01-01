"""Heartbeat recording and continuous API uptime window helpers."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Heartbeat, utc_now

logger = logging.getLogger(__name__)


def record_heartbeat(
    session: Session,
    component: str,
    instance_id: str,
    stale_seconds: int,
    now: datetime | None = None,
    status: str = "up",
    metadata: dict[str, Any] | None = None,
) -> Heartbeat:
    """Upsert a component heartbeat, resetting uptime_since after any stale gap."""
    ts = now or utc_now()
    row = session.get(Heartbeat, (component, instance_id))
    if row is None:
        row = Heartbeat(
            component=component,
            instance_id=instance_id,
            status=status,
            last_heartbeat_at=ts,
            uptime_since=ts,
            metadata_=metadata,
        )
        session.add(row)
        session.flush()
        return row

    gap_seconds = (ts - row.last_heartbeat_at).total_seconds()
    if status != "up" or row.status != "up" or gap_seconds > stale_seconds:
        row.uptime_since = ts

    row.status = status
    row.last_heartbeat_at = ts
    if metadata is not None:
        row.metadata_ = metadata
    session.flush()
    return row


def get_active_api_uptime_since(
    session: Session,
    stale_seconds: int,
    now: datetime | None = None,
) -> datetime | None:
    """Return the API continuous uptime_since if the latest API heartbeat is fresh.

    Returns None when no API heartbeat exists or when the latest heartbeat is stale
    (older than stale_seconds), signalling the offline checker to skip evaluation.
    """
    ts = now or utc_now()
    stmt = (
        select(Heartbeat)
        .where(Heartbeat.component == "api", Heartbeat.status == "up")
        .order_by(Heartbeat.last_heartbeat_at.desc())
        .limit(1)
    )
    row = session.scalar(stmt)
    if row is None:
        return None
    if (ts - row.last_heartbeat_at).total_seconds() > stale_seconds:
        return None
    return row.uptime_since
