"""Event processor worker (FOR UPDATE SKIP LOCKED, one event per transaction).

Run standalone:
  python -m backend.app.workers.processor
"""

from __future__ import annotations

import logging
import os
import random
import signal
import socket
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import configure_logging, device_id_var, event_id_var
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.rules import RuleRepository
from backend.app.db.session import get_session_factory, is_retryable_db_lock_error
from backend.app.services.heartbeats import mark_heartbeat_down, record_heartbeat
from backend.app.services.incidents import IncidentService
from backend.app.services.rules import evaluate_event_against_rule, rule_matches_device

logger = logging.getLogger(__name__)
_MAX_LOCK_RETRIES = 6


def compute_backoff_seconds(attempt_count: int, base_seconds: float) -> float:
    """Exponential backoff starting at base_seconds for attempt 1."""
    return base_seconds * (2 ** max(attempt_count - 1, 0))


def _record_event_failure(
    session_factory: sessionmaker,
    event_pk: int,
    error_message: str,
    settings: Settings,
) -> str:
    """Increment attempt_count in a separate short transaction and schedule retry or dead."""
    now = utc_now()
    with session_factory() as session:
        repo = EventRepository(session)
        event = repo.get_event_by_pk_for_update(event_pk)
        if event is None or event.status != "pending":
            return "ignored"

        event.attempt_count += 1
        event.last_error = error_message[:2000]

        if event.attempt_count >= settings.event_max_attempts:
            event.status = "dead"
            event.next_retry_at = None
            repo.add_activity(
                ActivityLog(
                    category="device",
                    action="event.dead",
                    entity_type="event",
                    entity_id=event.event_id,
                    device_id=event.device_id,
                    actor_type="system",
                    actor_id="processor",
                    summary=(
                        f"Event '{event.event_id}' marked dead after "
                        f"{event.attempt_count} failed attempts."
                    ),
                    details={"event_pk": event.id, "last_error": event.last_error[:500]},
                    created_at=now,
                )
            )
            repo.add_change(
                ChangeFeed(
                    entity_type="event",
                    entity_id=event.event_id,
                    action="dead",
                    payload={
                        "id": event.id,
                        "event_id": event.event_id,
                        "device_id": event.device_id,
                        "status": "dead",
                        "attempt_count": event.attempt_count,
                        "last_error": event.last_error[:500],
                    },
                    created_at=now,
                )
            )
            session.commit()
            logger.error(
                "Event marked dead",
                extra={
                    "device_id": event.device_id,
                    "event_id": event.event_id,
                    "attempts": event.attempt_count,
                    "error": event.last_error[:300],
                },
            )
            return "dead"

        delay = compute_backoff_seconds(event.attempt_count, settings.event_retry_base_seconds)
        event.next_retry_at = now + timedelta(seconds=delay)
        session.commit()
        logger.warning(
            "Event processing failed; scheduled retry",
            extra={
                "device_id": event.device_id,
                "event_id": event.event_id,
                "attempts": event.attempt_count,
                "retry_in_seconds": delay,
                "error": event.last_error[:300],
            },
        )
        return "retrying"


def process_next_event(
    session_factory: sessionmaker,
    settings: Settings,
    before_commit_hook: Callable[[Event], None] | None = None,
) -> str:
    """Claim and process a single pending event in one transaction.

    Returns one of: 'processed', 'idle', 'retrying', 'dead', 'lock_retry_exhausted', 'db_unavailable'.
    """
    for lock_attempt in range(_MAX_LOCK_RETRIES):
        now = utc_now()
        claimed_pk: int | None = None
        dev_tok = None
        evt_tok = None
        session = session_factory()
        try:
            event_repo = EventRepository(session)
            rule_repo = RuleRepository(session)
            incident_service = IncidentService(session, settings)

            event = event_repo.claim_next_pending_event(now)
            if event is None:
                session.rollback()
                return "idle"

            claimed_pk = event.id
            dev_tok = device_id_var.set(event.device_id)
            evt_tok = event_id_var.set(event.event_id)

            # Snapshot read avoids an explicit FOR UPDATE on devices, though InnoDB
            # still takes an implicit shared (S) lock on devices(id) for FK checks
            # when inserting into incidents and rule_evaluations. That can briefly
            # contend with ingestion's FOR UPDATE (X) lock on devices(id), so both
            # sides retry MySQL deadlock/lock-wait errors (1213/1205).
            device = session.get(Device, event.device_id)
            if device is None:
                raise ValueError(f"Referenced device '{event.device_id}' not found")

            rules = rule_repo.list_enabled_event_rules()
            for rule in rules:
                if not rule_matches_device(rule, device):
                    continue
                result = evaluate_event_against_rule(rule, event)
                if result.matched:
                    incident_service.handle_matched_event(
                        rule=rule,
                        device=device,
                        event=event,
                        match_reason=result.reason,
                        now=now,
                    )
                else:
                    rule_repo.add_evaluation(
                        RuleEvaluation(
                            event_id=event.id,
                            rule_id=rule.id,
                            device_id=device.id,
                            incident_id=None,
                            outcome="not_matched",
                            reason=result.reason[:500],
                            evaluated_at=now,
                        )
                    )

            event.status = "done"
            event.processed_at = now
            event.next_retry_at = None
            event.last_error = None
            event_repo.add_change(
                ChangeFeed(
                    entity_type="event",
                    entity_id=event.event_id,
                    action="processed",
                    payload={
                        "id": event.id,
                        "event_id": event.event_id,
                        "device_id": event.device_id,
                        "status": "done",
                        "processed_at": now.isoformat(),
                    },
                    created_at=now,
                )
            )

            if before_commit_hook is not None:
                before_commit_hook(event)

            session.commit()
            logger.info(
                "Event processed",
                extra={"device_id": event.device_id, "event_id": event.event_id, "event_pk": event.id},
            )
            return "processed"
        except (OperationalError, InterfaceError) as exc:
            session.rollback()
            if is_retryable_db_lock_error(exc):
                logger.warning(
                    "Retryable DB lock error in processor; retrying without counting attempt",
                    extra={"event_pk": claimed_pk, "lock_attempt": lock_attempt + 1},
                )
                time.sleep(0.05 * (lock_attempt + 1) + random.uniform(0, 0.05))
                continue
            logger.error(
                "Database unavailable during event processing; leaving attempt count unchanged",
                extra={"error": str(exc)},
            )
            return "db_unavailable"
        except Exception as exc:
            session.rollback()
            if claimed_pk is None:
                logger.error("Unexpected error before claiming event", extra={"error": str(exc)})
                return "db_unavailable"
            try:
                return _record_event_failure(session_factory, claimed_pk, str(exc), settings)
            except SQLAlchemyError as record_exc:
                logger.error(
                    "Failed to record event error due to DB issue",
                    extra={"event_pk": claimed_pk, "error": str(record_exc)},
                )
                return "db_unavailable"
        finally:
            if evt_tok is not None:
                event_id_var.reset(evt_tok)
            if dev_tok is not None:
                device_id_var.reset(dev_tok)
            session.close()

    return "lock_retry_exhausted"


def run_processor_loop(
    stop_check: Callable[[], bool] | None = None,
    settings: Settings | None = None,
    session_factory: sessionmaker | None = None,
) -> None:
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory()
    instance_id = f"{socket.gethostname()}:{os.getpid()}"
    last_hb = 0.0
    db_backoff = cfg.worker_poll_interval_seconds
    logger.info("Event processor worker started", extra={"instance_id": instance_id})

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
                            component="worker-processor",
                            instance_id=instance_id,
                            stale_seconds=cfg.heartbeat_stale_seconds,
                        )
                        hb_session.commit()
                    last_hb = mono
                except SQLAlchemyError as exc:
                    logger.error("Failed to record processor heartbeat", extra={"error": str(exc)})

            outcome = process_next_event(factory, cfg)
            if outcome == "processed":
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
                mark_heartbeat_down(hb_session, component="worker-processor", instance_id=instance_id)
                hb_session.commit()
        except SQLAlchemyError:
            pass

    logger.info("Event processor worker stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stopping = {"value": False}

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stopping["value"] = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    run_processor_loop(stop_check=lambda: stopping["value"], settings=settings)


if __name__ == "__main__":
    main()
