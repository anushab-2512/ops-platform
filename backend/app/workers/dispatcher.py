"""Notification outbox dispatcher worker.

HTTP delivery runs OUTSIDE any database transaction. Uses idempotency keys,
exponential backoff retries, stuck-send recovery, and a dead state.

Run standalone:
  python -m backend.app.workers.dispatcher
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import configure_logging
from backend.app.db.models import ActivityLog, ChangeFeed, utc_now
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.notifications import NotificationRepository
from backend.app.db.session import get_session_factory
from backend.app.services.heartbeats import mark_heartbeat_down, record_heartbeat

logger = logging.getLogger(__name__)


def compute_backoff_seconds(attempt_count: int, base_seconds: float) -> float:
    return base_seconds * (2 ** max(attempt_count - 1, 0))


def reclaim_stuck_notifications(
    session_factory: sessionmaker,
    settings: Settings,
    now: datetime | None = None,
) -> int:
    """Release notifications stuck in 'sending' longer than notification_lock_timeout_seconds."""
    ts = now or utc_now()
    stale_before = ts - timedelta(seconds=settings.notification_lock_timeout_seconds)
    reclaimed = 0

    with session_factory() as session:
        repo = NotificationRepository(session)
        event_repo = EventRepository(session)
        stuck = repo.list_stuck_sending(stale_before)
        for notif in stuck:
            notif.status = "failed"
            notif.locked_at = None
            notif.locked_by = None
            notif.next_retry_at = ts
            notif.last_error = (
                "Reclaimed stuck 'sending' lock after "
                f"{settings.notification_lock_timeout_seconds}s timeout."
            )
            notif.updated_at = ts
            reclaimed += 1
            event_repo.add_activity(
                ActivityLog(
                    category="notification",
                    action="notification.reclaimed",
                    entity_type="notification",
                    entity_id=str(notif.id),
                    device_id=None,
                    actor_type="system",
                    actor_id="dispatcher",
                    summary=f"Reclaimed stuck notification #{notif.id} for retry.",
                    details={"incident_id": notif.incident_id},
                    created_at=ts,
                )
            )
        if reclaimed:
            session.commit()
            logger.warning("Reclaimed stuck notifications", extra={"count": reclaimed})
    return reclaimed


def dispatch_next_notification(
    session_factory: sessionmaker,
    settings: Settings,
    instance_id: str = "dispatcher-1",
    http_client: httpx.Client | None = None,
    now: datetime | None = None,
) -> str:
    """Claim one due notification, deliver over HTTP outside DB tx, and finalize.

    Returns one of: 'sent', 'failed', 'dead', 'idle', 'db_unavailable'.
    """
    ts = now or utc_now()

    # Step 1: Claim and commit 'sending' state in a short transaction.
    try:
        with session_factory() as session:
            repo = NotificationRepository(session)
            notif = repo.claim_next_due_notification(ts, instance_id)
            if notif is None:
                return "idle"
            notif_id = notif.id
            idempotency_key = notif.idempotency_key
            destination = notif.destination
            body = {
                "idempotency_key": idempotency_key,
                "destination": destination,
                "channel": notif.channel,
                "payload": notif.payload,
            }
            session.commit()
    except SQLAlchemyError as exc:
        logger.error("Database unavailable claiming notification", extra={"error": str(exc)})
        return "db_unavailable"

    # Step 2: HTTP delivery strictly OUTSIDE any database transaction.
    delivery_error: str | None = None
    try:
        headers = {"Idempotency-Key": idempotency_key}
        if http_client is not None:
            resp = http_client.post(
                settings.notifier_url,
                json=body,
                headers=headers,
                timeout=settings.notification_http_timeout_seconds,
            )
        else:
            with httpx.Client(timeout=settings.notification_http_timeout_seconds) as client:
                resp = client.post(settings.notifier_url, json=body, headers=headers)
        if resp.status_code < 200 or resp.status_code >= 300:
            delivery_error = f"Notifier returned HTTP {resp.status_code}: {resp.text[:300]}"
    except httpx.HTTPError as exc:
        delivery_error = f"Notifier request failed: {exc}"

    # Step 3: Finalize delivery result in a short transaction.
    done_at = utc_now()
    try:
        with session_factory() as session:
            repo = NotificationRepository(session)
            event_repo = EventRepository(session)
            notif = repo.get_by_id_for_update(notif_id)
            if notif is None:
                return "idle"

            notif.attempt_count += 1
            notif.locked_at = None
            notif.locked_by = None
            notif.updated_at = done_at

            if delivery_error is None:
                notif.status = "sent"
                notif.sent_at = done_at
                notif.next_retry_at = None
                notif.last_error = None
                event_repo.add_activity(
                    ActivityLog(
                        category="notification",
                        action="notification.sent",
                        entity_type="notification",
                        entity_id=str(notif.id),
                        device_id=None,
                        actor_type="system",
                        actor_id="dispatcher",
                        summary=(
                            f"Sent notification #{notif.id} for incident #{notif.incident_id} "
                            f"to {notif.destination}."
                        ),
                        details={"incident_id": notif.incident_id, "operator_id": notif.operator_id},
                        created_at=done_at,
                    )
                )
                event_repo.add_change(
                    ChangeFeed(
                        entity_type="notification",
                        entity_id=str(notif.id),
                        action="sent",
                        payload={
                            "id": notif.id,
                            "incident_id": notif.incident_id,
                            "status": "sent",
                            "sent_at": done_at.isoformat(),
                        },
                        created_at=done_at,
                    )
                )
                session.commit()
                logger.info(
                    "Notification sent",
                    extra={"notification_id": notif.id, "incident_id": notif.incident_id},
                )
                return "sent"

            notif.last_error = delivery_error[:2000]
            if notif.attempt_count >= settings.notification_max_attempts:
                notif.status = "dead"
                notif.next_retry_at = None
                action = "notification.dead"
                outcome = "dead"
                summary = (
                    f"Notification #{notif.id} marked dead after "
                    f"{notif.attempt_count} failed attempts."
                )
            else:
                delay = compute_backoff_seconds(
                    notif.attempt_count, settings.notification_retry_base_seconds
                )
                notif.status = "failed"
                notif.next_retry_at = done_at + timedelta(seconds=delay)
                action = "notification.failed"
                outcome = "failed"
                summary = (
                    f"Notification #{notif.id} failed (attempt {notif.attempt_count}); "
                    f"retrying in {delay:.1f}s."
                )

            event_repo.add_activity(
                ActivityLog(
                    category="notification",
                    action=action,
                    entity_type="notification",
                    entity_id=str(notif.id),
                    device_id=None,
                    actor_type="system",
                    actor_id="dispatcher",
                    summary=summary,
                    details={
                        "incident_id": notif.incident_id,
                        "error": notif.last_error[:300],
                    },
                    created_at=done_at,
                )
            )
            event_repo.add_change(
                ChangeFeed(
                    entity_type="notification",
                    entity_id=str(notif.id),
                    action=outcome,
                    payload={
                        "id": notif.id,
                        "incident_id": notif.incident_id,
                        "status": outcome,
                        "attempt_count": notif.attempt_count,
                        "last_error": notif.last_error[:300],
                    },
                    created_at=done_at,
                )
            )
            session.commit()
            logger.warning(
                "Notification delivery failed",
                extra={
                    "notification_id": notif.id,
                    "incident_id": notif.incident_id,
                    "status": outcome,
                    "attempts": notif.attempt_count,
                    "error": delivery_error[:300],
                },
            )
            return outcome
    except SQLAlchemyError as exc:
        logger.error(
            "Database unavailable finalizing notification delivery",
            extra={"notification_id": notif_id, "error": str(exc)},
        )
        return "db_unavailable"


def run_dispatcher_loop(
    stop_check: Callable[[], bool] | None = None,
    settings: Settings | None = None,
    session_factory: sessionmaker | None = None,
) -> None:
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory()
    instance_id = f"{socket.gethostname()}:{os.getpid()}"
    last_hb = 0.0
    last_reclaim = 0.0
    db_backoff = cfg.worker_poll_interval_seconds
    logger.info("Notification dispatcher worker started", extra={"instance_id": instance_id})

    try:
        while True:
            if stop_check is not None and stop_check():
                break

            mono = time.monotonic()
            if mono - last_hb >= cfg.heartbeat_interval_seconds:
                try:
                    with factory() as hb_session:
                        record_heartbeat(
                            hb_session,
                            component="worker-dispatcher",
                            instance_id=instance_id,
                            stale_seconds=cfg.heartbeat_stale_seconds,
                        )
                        hb_session.commit()
                    last_hb = mono
                except SQLAlchemyError as exc:
                    logger.error("Failed to record dispatcher heartbeat", extra={"error": str(exc)})

            if mono - last_reclaim >= cfg.offline_check_interval_seconds:
                try:
                    reclaim_stuck_notifications(factory, cfg)
                    last_reclaim = mono
                except SQLAlchemyError as exc:
                    logger.error("Failed to reclaim stuck notifications", extra={"error": str(exc)})

            outcome = dispatch_next_notification(factory, cfg, instance_id=instance_id)
            if outcome in ("sent", "failed", "dead"):
                db_backoff = cfg.worker_poll_interval_seconds
                continue
            if outcome == "db_unavailable":
                time.sleep(db_backoff)
                db_backoff = min(db_backoff * 2, 10.0)
                continue
            db_backoff = cfg.worker_poll_interval_seconds
            time.sleep(cfg.worker_poll_interval_seconds)
    finally:
        try:
            with factory() as hb_session:
                mark_heartbeat_down(hb_session, component="worker-dispatcher", instance_id=instance_id)
                hb_session.commit()
        except SQLAlchemyError:
            pass

    logger.info("Notification dispatcher worker stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stopping = {"value": False}

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stopping["value"] = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    run_dispatcher_loop(stop_check=lambda: stopping["value"], settings=settings)


if __name__ == "__main__":
    main()
