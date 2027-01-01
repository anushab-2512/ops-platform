"""Read routes for overview stats, activity, operators, locations, and SSE live stream."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Incident,
    Location,
    Notification,
    Operator,
    RejectedEvent,
    utc_now,
)
from backend.app.db.session import get_db, get_session_factory
from backend.app.services.heartbeats import serialize_heartbeats

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["stream"])
metrics_router = APIRouter(tags=["observability"])


def read_change_feed_batch(
    session: Session,
    cursor: int,
    overlap_window: int,
    seen_ids: set[int],
    seen_order: deque[int],
    limit: int = 200,
    max_seen: int = 2000,
) -> tuple[list[dict[str, Any]], int]:
    """Read change_feed with an overlap window and deduplicate out-of-order commits."""
    start_id = max(0, cursor - overlap_window)
    stmt = (
        select(ChangeFeed)
        .where(ChangeFeed.id > start_id)
        .order_by(ChangeFeed.id.asc())
        .limit(limit)
    )
    rows = list(session.scalars(stmt).all())
    emitted: list[dict[str, Any]] = []
    next_cursor = cursor

    for row in rows:
        if row.id in seen_ids:
            continue
        seen_ids.add(row.id)
        seen_order.append(row.id)
        if len(seen_order) > max_seen:
            evicted = seen_order.popleft()
            seen_ids.discard(evicted)
        if row.id > next_cursor:
            next_cursor = row.id
        emitted.append(
            {
                "id": row.id,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "action": row.action,
                "payload": row.payload,
                "created_at": row.created_at.isoformat(),
            }
        )

    return emitted, next_cursor


@router.get("/overview")
def get_overview(db: Session = Depends(get_db)) -> dict[str, Any]:
    now = utc_now()
    try:
        dev_rows = dict(
            db.execute(select(Device.status, func.count()).group_by(Device.status)).all()
        )
        inc_rows = dict(
            db.execute(select(Incident.status, func.count()).group_by(Incident.status)).all()
        )
        evt_rows = dict(
            db.execute(select(Event.status, func.count()).group_by(Event.status)).all()
        )
        notif_rows = dict(
            db.execute(
                select(Notification.status, func.count()).group_by(Notification.status)
            ).all()
        )
        oldest_pending = db.scalar(
            select(func.min(Event.received_at)).where(Event.status == "pending")
        )
        oldest_pending_age_s = (
            max(0.0, (now - oldest_pending).total_seconds())
            if oldest_pending is not None
            else None
        )
        rejected_total = int(
            db.scalar(select(func.count()).select_from(RejectedEvent)) or 0
        )
        latest_change_id = int(
            db.scalar(select(func.coalesce(func.max(ChangeFeed.id), 0))) or 0
        )
        settings = get_settings()
        heartbeats = serialize_heartbeats(db, stale_seconds=settings.heartbeat_stale_seconds, now=now)
        return {
            "generated_at": now.isoformat(),
            "devices": {
                "total": sum(dev_rows.values()),
                "online": int(dev_rows.get("online", 0)),
                "offline": int(dev_rows.get("offline", 0)),
                "unknown": int(dev_rows.get("unknown", 0)),
            },
            "incidents": {
                "open": int(inc_rows.get("open", 0)),
                "acknowledged": int(inc_rows.get("acknowledged", 0)),
                "resolved": int(inc_rows.get("resolved", 0)),
            },
            "events": {
                "pending": int(evt_rows.get("pending", 0)),
                "done": int(evt_rows.get("done", 0)),
                "dead": int(evt_rows.get("dead", 0)),
                "rejected": rejected_total,
                "oldest_pending_age_seconds": (
                    round(oldest_pending_age_s, 2)
                    if oldest_pending_age_s is not None
                    else None
                ),
            },
            "notifications": {
                "pending": int(notif_rows.get("pending", 0)),
                "sending": int(notif_rows.get("sending", 0)),
                "sent": int(notif_rows.get("sent", 0)),
                "failed": int(notif_rows.get("failed", 0)),
                "dead": int(notif_rows.get("dead", 0)),
            },
            "latest_change_id": latest_change_id,
            "heartbeats": heartbeats,
        }
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during get_overview", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@metrics_router.get("/metrics")
def get_metrics(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Operational metrics: backlog, oldest pending age, failures, notifications, heartbeats."""
    settings = get_settings()
    now = utc_now()
    try:
        pending_count = int(
            db.scalar(select(func.count()).select_from(Event).where(Event.status == "pending")) or 0
        )
        dead_events = int(
            db.scalar(select(func.count()).select_from(Event).where(Event.status == "dead")) or 0
        )
        rejected_events = int(
            db.scalar(select(func.count()).select_from(RejectedEvent)) or 0
        )
        oldest_pending = db.scalar(
            select(func.min(Event.received_at)).where(Event.status == "pending")
        )
        oldest_pending_age_s = (
            round(max(0.0, (now - oldest_pending).total_seconds()), 2)
            if oldest_pending is not None
            else None
        )
        notif_rows = dict(
            db.execute(
                select(Notification.status, func.count()).group_by(Notification.status)
            ).all()
        )
        heartbeats = serialize_heartbeats(db, stale_seconds=settings.heartbeat_stale_seconds, now=now)
        return {
            "timestamp": now.isoformat(),
            "backlog": {
                "pending_events": pending_count,
                "max_pending_backlog": settings.max_pending_backlog,
                "oldest_pending_age_seconds": oldest_pending_age_s,
            },
            "failures": {
                "dead_events": dead_events,
                "rejected_events": rejected_events,
            },
            "notifications": {
                "pending": int(notif_rows.get("pending", 0)),
                "sending": int(notif_rows.get("sending", 0)),
                "sent": int(notif_rows.get("sent", 0)),
                "failed": int(notif_rows.get("failed", 0)),
                "dead": int(notif_rows.get("dead", 0)),
            },
            "heartbeats": heartbeats,
        }
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during get_metrics", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/activity")
def list_activity(
    category: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    try:
        stmt = select(ActivityLog).order_by(ActivityLog.id.desc()).limit(limit)
        if category is not None:
            stmt = stmt.where(ActivityLog.category == category)
        rows = db.scalars(stmt).all()
        return [
            {
                "id": r.id,
                "category": r.category,
                "action": r.action,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "device_id": r.device_id,
                "actor_type": r.actor_type,
                "actor_id": r.actor_id,
                "summary": r.summary,
                "details": r.details,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_activity", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/operators")
def list_operators(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    try:
        rows = db.scalars(
            select(Operator).where(Operator.is_active.is_(True)).order_by(Operator.id.asc())
        ).all()
        return [
            {
                "id": op.id,
                "name": op.name,
                "email": op.email,
                "is_active": op.is_active,
            }
            for op in rows
        ]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_operators", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/locations")
def list_locations(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    try:
        rows = db.scalars(select(Location).order_by(Location.id.asc())).all()
        return [
            {"id": loc.id, "code": loc.code, "name": loc.name, "timezone": loc.timezone}
            for loc in rows
        ]
    except SQLAlchemyError as exc:
        logger.error("Database unavailable during list_locations", extra={"error": str(exc)})
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@router.get("/stream")
async def stream_changes(
    request: Request,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    last_event_id_query: int | None = Query(default=None, alias="last_event_id"),
):
    """Server-Sent Events stream backed by change_feed with overlap-window deduplication."""
    settings = get_settings()
    session_factory = get_session_factory()

    initial_cursor: int | None = last_event_id_query
    if initial_cursor is None and last_event_id_header:
        try:
            initial_cursor = int(last_event_id_header)
        except ValueError:
            initial_cursor = None

    async def event_generator():
        seen_ids: set[int] = set()
        seen_order: deque[int] = deque()

        if initial_cursor is None:
            try:
                with session_factory() as s:
                    cursor = int(s.scalar(select(func.coalesce(func.max(ChangeFeed.id), 0))) or 0)
            except SQLAlchemyError:
                cursor = 0
        else:
            cursor = max(0, initial_cursor)

        yield f"event: ready\ndata: {json.dumps({'cursor': cursor})}\n\n"

        idle_ticks = 0
        while True:
            if await request.is_disconnected():
                break

            try:
                with session_factory() as s:
                    items, cursor = read_change_feed_batch(
                        session=s,
                        cursor=cursor,
                        overlap_window=settings.sse_overlap_id_window,
                        seen_ids=seen_ids,
                        seen_order=seen_order,
                    )
            except SQLAlchemyError as exc:
                logger.warning("SSE database read failed", extra={"error": str(exc)})
                yield f"event: stream_error\ndata: {json.dumps({'detail': 'Database unavailable'})}\n\n"
                await asyncio.sleep(2.0)
                continue

            if items:
                idle_ticks = 0
                for item in items:
                    yield (
                        f"id: {item['id']}\n"
                        f"event: change\n"
                        f"data: {json.dumps(item)}\n\n"
                    )
            else:
                idle_ticks += 1
                if idle_ticks >= 4:
                    idle_ticks = 0
                    yield f": keepalive {utc_now().isoformat()}\n\n"

            await asyncio.sleep(settings.sse_poll_interval_seconds)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
