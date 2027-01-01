"""Heartbeat recording, effective status, cleanup, and continuous uptime helpers."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.db.models import Heartbeat, utc_now

logger = logging.getLogger(__name__)


def effective_heartbeat_status(
    hb: Heartbeat,
    stale_seconds: int,
    now: datetime | None = None,
) -> tuple[str, float]:
    """Return (effective_status, age_seconds) for a heartbeat row.

    Rows explicitly marked 'down' stay 'down'. Otherwise:
    - age > stale_seconds * 3  -> 'down'
    - age > stale_seconds      -> 'stale'
    - otherwise                -> hb.status ('up' / 'degraded')
    """
    ts = now or utc_now()
    age_seconds = max(0.0, (ts - hb.last_heartbeat_at).total_seconds())
    if hb.status == "down":
        return "down", round(age_seconds, 1)
    if age_seconds > stale_seconds * 3:
        return "down", round(age_seconds, 1)
    if age_seconds > stale_seconds:
        return "stale", round(age_seconds, 1)
    return hb.status, round(age_seconds, 1)


def serialize_heartbeats(
    session: Session,
    stale_seconds: int,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    ts = now or utc_now()
    rows = session.scalars(
        select(Heartbeat).order_by(Heartbeat.component.asc(), Heartbeat.instance_id.asc())
    ).all()
    items: list[dict[str, Any]] = []
    for hb in rows:
        eff_status, age_s = effective_heartbeat_status(hb, stale_seconds, now=ts)
        items.append(
            {
                "component": hb.component,
                "instance_id": hb.instance_id,
                "status": eff_status,
                "reported_status": hb.status,
                "age_seconds": age_s,
                "last_heartbeat_at": hb.last_heartbeat_at.isoformat(),
                "uptime_since": hb.uptime_since.isoformat(),
            }
        )
    return items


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


def mark_heartbeat_down(
    session: Session,
    component: str,
    instance_id: str,
    now: datetime | None = None,
) -> None:
    """Mark a stopping instance as 'down' so restarts never reuse a dead row."""
    ts = now or utc_now()
    row = session.get(Heartbeat, (component, instance_id))
    if row is not None:
        row.status = "down"
        row.last_heartbeat_at = ts
        session.flush()


def cleanup_old_heartbeats(
    session: Session,
    max_age_seconds: int,
    now: datetime | None = None,
) -> int:
    """Delete stale/stopped heartbeat rows older than max_age_seconds."""
    ts = now or utc_now()
    cutoff = ts - timedelta(seconds=max_age_seconds)
    result = session.execute(
        delete(Heartbeat).where(Heartbeat.last_heartbeat_at < cutoff)
    )
    return int(result.rowcount or 0)


def get_active_api_uptime_since(
    session: Session,
    stale_seconds: int,
    now: datetime | None = None,
) -> datetime | None:
    """Return the API continuous uptime_since if the latest API heartbeat is fresh.

    Returns None when no API heartbeat exists or when the latest heartbeat is stale
    (older than stale_seconds) or marked down, signalling the offline checker to skip.
    """
    return get_active_component_uptime_since(
        session,
        component="api",
        stale_seconds=stale_seconds,
        now=now,
    )


def get_active_component_uptime_since(
    session: Session,
    component: str,
    stale_seconds: int,
    now: datetime | None = None,
) -> datetime | None:
    ts = now or utc_now()
    stmt = (
        select(Heartbeat)
        .where(Heartbeat.component == component, Heartbeat.status == "up")
        .order_by(Heartbeat.last_heartbeat_at.desc())
        .limit(1)
    )
    row = session.scalar(stmt)
    if row is None:
        return None
    if (ts - row.last_heartbeat_at).total_seconds() > stale_seconds:
        return None
    return row.uptime_since
