"""Offline device checker worker driven by continuous API uptime heartbeats.

Run standalone:
  python -m backend.app.workers.offline_checker
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import configure_logging
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Incident,
    Rule,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.repositories.events import EventRepository
from backend.app.db.repositories.incidents import IncidentRepository
from backend.app.db.repositories.rules import RuleRepository
from backend.app.db.session import get_session_factory
from backend.app.services.heartbeats import (
    cleanup_old_heartbeats,
    get_active_api_uptime_since,
    mark_heartbeat_down,
    record_heartbeat,
)
from backend.app.services.incidents import make_open_key
from backend.app.services.notifications import enqueue_incident_notifications
from backend.app.services.rules import rule_matches_device

logger = logging.getLogger(__name__)


def _latest_rule_eval_outcome(session, rule_id: int, device_id: str) -> str | None:
    stmt = (
        select(RuleEvaluation.outcome)
        .where(
            RuleEvaluation.rule_id == rule_id,
            RuleEvaluation.device_id == device_id,
        )
        .order_by(desc(RuleEvaluation.evaluated_at), desc(RuleEvaluation.id))
        .limit(1)
    )
    return session.scalar(stmt)


def _record_eval_if_changed(
    session,
    rule_repo: RuleRepository,
    rule_id: int,
    device_id: str,
    incident_id: int | None,
    outcome: str,
    reason: str,
    now: datetime,
) -> bool:
    """Write a rule_evaluations row only when the outcome differs from the last one."""
    prev = _latest_rule_eval_outcome(session, rule_id, device_id)
    if prev == outcome:
        return False
    rule_repo.add_evaluation(
        RuleEvaluation(
            event_id=None,
            rule_id=rule_id,
            device_id=device_id,
            incident_id=incident_id,
            outcome=outcome,
            reason=reason[:500],
            evaluated_at=now,
        )
    )
    return True


def _prior_incident_for_silence(
    session, rule_id: int, device_id: str, raw_silence_marker: datetime
) -> Incident | None:
    stmt = (
        select(Incident)
        .where(
            Incident.rule_id == rule_id,
            Incident.device_id == device_id,
            Incident.silence_started_at.is_not(None),
            Incident.silence_started_at >= raw_silence_marker,
        )
        .order_by(Incident.id.desc())
        .limit(1)
    )
    return session.scalar(stmt)


def run_offline_check_once(
    session_factory: sessionmaker,
    settings: Settings,
    now: datetime | None = None,
    checker_uptime_since: datetime | None = None,
) -> dict[str, Any]:
    """Run one offline detection sweep across all devices.

    Skips evaluation completely when the latest API heartbeat is missing or stale.
    When checker_uptime_since is provided, silence is counted only after BOTH the
    API and the offline checker have been continuously up (prevents false alarms
    right after a combined restart, even after a hard kill).
    """
    ts = now or utc_now()
    summary: dict[str, Any] = {
        "status": "ok",
        "devices_marked_offline": 0,
        "incidents_opened": 0,
        "evaluations_written": 0,
        "notifications_queued": 0,
    }

    with session_factory() as session:
        api_uptime_since = get_active_api_uptime_since(
            session,
            stale_seconds=settings.heartbeat_stale_seconds,
            now=ts,
        )
        if api_uptime_since is None:
            logger.warning("Skipping offline check: latest API heartbeat is missing or stale")
            return {"status": "skipped_stale_heartbeat"}

        effective_uptime_since = (
            max(api_uptime_since, checker_uptime_since)
            if checker_uptime_since is not None
            else api_uptime_since
        )

        event_repo = EventRepository(session)
        rule_repo = RuleRepository(session)
        incident_repo = IncidentRepository(session)

        offline_rules = list(
            session.scalars(
                select(Rule)
                .where(Rule.enabled.is_(True), Rule.rule_type == "offline")
                .order_by(Rule.id.asc())
            ).all()
        )
        device_ids = list(session.scalars(select(Device.id).order_by(Device.id.asc())).all())

        for device_id in device_ids:
            device = session.scalar(
                select(Device).where(Device.id == device_id).with_for_update()
            )
            if device is None:
                continue

            # Raw marker tracks the actual silence period (unchanged across API restarts).
            raw_silence_marker = device.last_seen_at or device.created_at
            # Effective silence only counts continuous API + checker uptime.
            silence_ref = max(raw_silence_marker, effective_uptime_since)
            silence_seconds = max(0.0, (ts - silence_ref).total_seconds())

            # Mark device offline using DEFAULT_OFFLINE_AFTER_SECONDS even if no offline rule exists.
            if (
                silence_seconds >= settings.default_offline_after_seconds
                and device.status != "offline"
            ):
                old_status = device.status
                device.status = "offline"
                device.updated_at = ts
                summary["devices_marked_offline"] += 1
                event_repo.add_activity(
                    ActivityLog(
                        category="device",
                        action="device.offline",
                        entity_type="device",
                        entity_id=device.id,
                        device_id=device.id,
                        actor_type="system",
                        actor_id="offline_checker",
                        summary=(
                            f"Device '{device.id}' changed status from {old_status} to offline "
                            f"after {int(silence_seconds)}s of silence."
                        ),
                        details={
                            "previous_status": old_status,
                            "new_status": "offline",
                            "silence_seconds": int(silence_seconds),
                            "default_offline_after_seconds": settings.default_offline_after_seconds,
                        },
                        created_at=ts,
                    )
                )
                event_repo.add_change(
                    ChangeFeed(
                        entity_type="device",
                        entity_id=device.id,
                        action="status_changed",
                        payload={
                            "id": device.id,
                            "previous_status": old_status,
                            "status": "offline",
                            "last_seen_at": (
                                device.last_seen_at.isoformat() if device.last_seen_at else None
                            ),
                        },
                        created_at=ts,
                    )
                )

            for rule in offline_rules:
                if not rule_matches_device(rule, device):
                    continue
                threshold_s = rule.offline_after_seconds or settings.default_offline_after_seconds
                if silence_seconds < threshold_s:
                    wrote = _record_eval_if_changed(
                        session=session,
                        rule_repo=rule_repo,
                        rule_id=rule.id,
                        device_id=device.id,
                        incident_id=None,
                        outcome="not_matched",
                        reason=(
                            f"Silent {int(silence_seconds)}s < {threshold_s}s of continuous "
                            "API uptime."
                        ),
                        now=ts,
                    )
                    if wrote:
                        summary["evaluations_written"] += 1
                    continue

                open_key = make_open_key(rule.id, device.id)
                active = incident_repo.get_active_by_open_key_for_update(open_key)
                if active is not None:
                    # Repeated offline checks must NOT increment occurrence_count.
                    wrote = _record_eval_if_changed(
                        session=session,
                        rule_repo=rule_repo,
                        rule_id=rule.id,
                        device_id=device.id,
                        incident_id=active.id,
                        outcome="suppressed",
                        reason=(
                            f"Device remains silent ({int(silence_seconds)}s); active offline "
                            f"incident #{active.id} unchanged."
                        ),
                        now=ts,
                    )
                    if wrote:
                        summary["evaluations_written"] += 1
                    continue

                prior = _prior_incident_for_silence(
                    session, rule.id, device.id, raw_silence_marker
                )
                if prior is not None:
                    # One offline incident per silence period even after resolution.
                    wrote = _record_eval_if_changed(
                        session=session,
                        rule_repo=rule_repo,
                        rule_id=rule.id,
                        device_id=device.id,
                        incident_id=prior.id,
                        outcome="suppressed",
                        reason=(
                            f"Offline incident #{prior.id} already handled for this silence "
                            "period; waiting for device to report again."
                        ),
                        now=ts,
                    )
                    if wrote:
                        summary["evaluations_written"] += 1
                    continue

                inc = Incident(
                    rule_id=rule.id,
                    device_id=device.id,
                    status="open",
                    severity=rule.severity,
                    title=f"{rule.name} on {device.id}",
                    summary=(
                        f"Device '{device.id}' silent for {int(silence_seconds)}s "
                        f"(threshold {threshold_s}s)."
                    ),
                    open_key=open_key,
                    occurrence_count=1,
                    first_event_at=None,
                    last_event_at=None,
                    silence_started_at=raw_silence_marker,
                    opened_at=ts,
                    updated_at=ts,
                )
                inserted = incident_repo.try_insert_incident(inc)
                if not inserted:
                    continue

                summary["incidents_opened"] += 1
                queued = enqueue_incident_notifications(
                    session=session,
                    incident=inc,
                    device=device,
                    rule=rule,
                    now=ts,
                )
                summary["notifications_queued"] += queued
                event_repo.add_activity(
                    ActivityLog(
                        category="incident",
                        action="incident.opened",
                        entity_type="incident",
                        entity_id=str(inc.id),
                        device_id=device.id,
                        actor_type="system",
                        actor_id="offline_checker",
                        summary=(
                            f"Opened {rule.severity} offline incident #{inc.id}: "
                            f"{rule.name} on '{device.id}'."
                        ),
                        details={
                            "rule_id": rule.id,
                            "silence_seconds": int(silence_seconds),
                            "silence_started_at": raw_silence_marker.isoformat(),
                        },
                        created_at=ts,
                    )
                )
                event_repo.add_change(
                    ChangeFeed(
                        entity_type="incident",
                        entity_id=str(inc.id),
                        action="created",
                        payload={
                            "id": inc.id,
                            "rule_id": inc.rule_id,
                            "device_id": inc.device_id,
                            "status": inc.status,
                            "severity": inc.severity,
                            "title": inc.title,
                            "occurrence_count": inc.occurrence_count,
                            "opened_at": inc.opened_at.isoformat(),
                        },
                        created_at=ts,
                    )
                )
                wrote = _record_eval_if_changed(
                    session=session,
                    rule_repo=rule_repo,
                    rule_id=rule.id,
                    device_id=device.id,
                    incident_id=inc.id,
                    outcome="matched",
                    reason=(
                        f"Device silent for {int(silence_seconds)}s >= {threshold_s}s of "
                        "continuous API uptime."
                    ),
                    now=ts,
                )
                if wrote:
                    summary["evaluations_written"] += 1

        session.commit()
    return summary


def run_offline_checker_loop(
    stop_check: Callable[[], bool] | None = None,
    settings: Settings | None = None,
    session_factory: sessionmaker | None = None,
) -> None:
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory()
    instance_id = f"{socket.gethostname()}:{os.getpid()}"
    started_at = utc_now()
    db_backoff = float(cfg.offline_check_interval_seconds)
    logger.info("Offline checker worker started", extra={"instance_id": instance_id})

    try:
        while True:
            if stop_check is not None and stop_check():
                break
            try:
                with factory() as hb_session:
                    hb = record_heartbeat(
                        hb_session,
                        component="worker-offline",
                        instance_id=instance_id,
                        stale_seconds=cfg.heartbeat_stale_seconds,
                    )
                    cleanup_old_heartbeats(
                        hb_session,
                        max_age_seconds=max(300, cfg.heartbeat_stale_seconds * 15),
                    )
                    checker_uptime_since = hb.uptime_since
                    hb_session.commit()
                result = run_offline_check_once(
                    factory,
                    cfg,
                    checker_uptime_since=max(started_at, checker_uptime_since),
                )
                if (
                    result.get("devices_marked_offline", 0)
                    or result.get("incidents_opened", 0)
                    or result.get("status") == "skipped_stale_heartbeat"
                ):
                    logger.info("Offline check sweep", extra=result)
                db_backoff = float(cfg.offline_check_interval_seconds)
                time.sleep(cfg.offline_check_interval_seconds)
            except SQLAlchemyError as exc:
                logger.error(
                    "Database unavailable during offline check; backing off",
                    extra={"error": str(exc)},
                )
                time.sleep(db_backoff)
                db_backoff = min(db_backoff * 2, 10.0)
    finally:
        try:
            with factory() as hb_session:
                mark_heartbeat_down(hb_session, component="worker-offline", instance_id=instance_id)
                hb_session.commit()
        except SQLAlchemyError:
            pass

    logger.info("Offline checker worker stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stopping = {"value": False}

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stopping["value"] = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    run_offline_checker_loop(stop_check=lambda: stopping["value"], settings=settings)


if __name__ == "__main__":
    main()
