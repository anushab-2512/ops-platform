"""Integration tests for heartbeats, offline detection, outbox, dispatcher, and mock notifier."""

from __future__ import annotations

import uuid
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ActivityLog,
    Device,
    Incident,
    Location,
    Notification,
    Operator,
    OperatorLocation,
    Rule,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.session import create_session_factory, get_db
from backend.app.main import app
from backend.app.services.heartbeats import get_active_api_uptime_since, record_heartbeat
from backend.app.workers import dispatcher, offline_checker, processor
from notifier.app import create_notifier_app


def _seed_fleet(db_session):
    now = utc_now()
    loc_north = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    loc_east = Location(code="cold-storage-east", name="Cold Storage East", created_at=now)
    op_alice = Operator(
        name="Alice", email="alice@test.local", webhook_target="op:alice", is_active=True, created_at=now
    )
    op_bob = Operator(
        name="Bob", email="bob@test.local", webhook_target="op:bob", is_active=False, created_at=now
    )
    db_session.add_all([loc_north, loc_east, op_alice, op_bob])
    db_session.flush()

    db_session.add_all(
        [
            OperatorLocation(operator_id=op_alice.id, location_id=loc_north.id),
            OperatorLocation(operator_id=op_bob.id, location_id=loc_north.id),
        ]
    )

    key_north = generate_api_key()
    key_east = generate_api_key()
    dev_north = Device(
        id="sensor-north-01",
        name="North Sensor",
        location_id=loc_north.id,
        device_type="sensor",
        api_key_hash=hash_api_key(key_north),
        status="online",
        last_seen_at=now - timedelta(minutes=10),
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(minutes=10),
    )
    dev_east = Device(
        id="freezer-east-01",
        name="East Freezer",
        location_id=loc_east.id,
        device_type="freezer",
        api_key_hash=hash_api_key(key_east),
        status="online",
        last_seen_at=now - timedelta(minutes=10),
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(minutes=10),
    )
    db_session.add_all([dev_north, dev_east])
    db_session.commit()
    return {
        "loc_north": loc_north,
        "loc_east": loc_east,
        "op_alice": op_alice,
        "key_north": key_north,
        "key_east": key_east,
    }


def _make_client(migrated_test_engine):
    factory = create_session_factory(migrated_test_engine)

    def _override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return TestClient(app), factory


@pytest.fixture(autouse=True)
def _cleanup_overrides():
    yield
    app.dependency_overrides.clear()


def test_heartbeat_resets_uptime_since_after_stale_gap(db_session, migrated_test_engine) -> None:
    factory = create_session_factory(migrated_test_engine)
    t0 = utc_now() - timedelta(minutes=5)

    with factory() as s:
        hb1 = record_heartbeat(s, "api", "inst-1", stale_seconds=20, now=t0)
        s.commit()
        assert hb1.uptime_since == t0

    # Fresh heartbeat keeps uptime_since unchanged.
    with factory() as s:
        hb2 = record_heartbeat(s, "api", "inst-1", stale_seconds=20, now=t0 + timedelta(seconds=10))
        s.commit()
        assert hb2.uptime_since == t0
        assert get_active_api_uptime_since(s, stale_seconds=20, now=t0 + timedelta(seconds=25)) == t0
        # Older than 20s since last_heartbeat_at -> stale (None).
        assert get_active_api_uptime_since(s, stale_seconds=20, now=t0 + timedelta(seconds=40)) is None

    # After stale gap, uptime_since resets.
    t_restart = t0 + timedelta(seconds=60)
    with factory() as s:
        hb3 = record_heartbeat(s, "api", "inst-1", stale_seconds=20, now=t_restart)
        s.commit()
        assert hb3.uptime_since == t_restart


def test_offline_checker_skips_stale_heartbeat_and_no_false_alarm_after_outage(
    db_session, migrated_test_engine
) -> None:
    _seed_fleet(db_session)
    _, factory = _make_client(migrated_test_engine)
    settings = Settings(heartbeat_stale_seconds=20, default_offline_after_seconds=120)
    now = utc_now()

    # No API heartbeat at all -> skip.
    res_missing = offline_checker.run_offline_check_once(factory, settings, now=now)
    assert res_missing["status"] == "skipped_stale_heartbeat"

    # Stale API heartbeat -> skip.
    with factory() as s:
        record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now - timedelta(seconds=60))
        s.commit()
    res_stale = offline_checker.run_offline_check_once(factory, settings, now=now)
    assert res_stale["status"] == "skipped_stale_heartbeat"

    # API just recovered 10s ago -> devices seen 10m ago must NOT trigger false offline alarms!
    with factory() as s:
        record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now)
        # Force uptime_since to now - 10s.
        hb = record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now + timedelta(seconds=10))
        hb.uptime_since = now - timedelta(seconds=10)
        s.commit()

    res_fresh = offline_checker.run_offline_check_once(factory, settings, now=now + timedelta(seconds=10))
    assert res_fresh["status"] == "ok"
    assert res_fresh["devices_marked_offline"] == 0

    with factory() as s:
        assert s.get(Device, "sensor-north-01").status == "online"


def test_default_timeout_offline_without_rule_and_single_incident_per_silence_period(
    db_session, migrated_test_engine
) -> None:
    fleet = _seed_fleet(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings(heartbeat_stale_seconds=20, default_offline_after_seconds=120)
    now = utc_now()

    # API has been continuously up for 5 minutes.
    with factory() as s:
        hb = record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now)
        hb.uptime_since = now - timedelta(minutes=5)
        s.commit()

    # No offline rule exists yet -> devices are still marked offline by default timeout.
    res = offline_checker.run_offline_check_once(factory, settings, now=now)
    assert res["devices_marked_offline"] == 2
    assert res["incidents_opened"] == 0
    with factory() as s:
        assert s.get(Device, "sensor-north-01").status == "offline"
        assert s.get(Device, "freezer-east-01").status == "offline"

    # Now add an offline rule (60s) targeting only sensor-north-01.
    rule = client.post(
        "/api/v1/rules",
        json={
            "name": "Silent 60s",
            "rule_type": "offline",
            "severity": "high",
            "device_id": "sensor-north-01",
            "offline_after_seconds": 60,
        },
    ).json()

    # First check opens 1 offline incident and queues 1 notification (only active Alice, not inactive Bob).
    res1 = offline_checker.run_offline_check_once(factory, settings, now=now)
    assert res1["incidents_opened"] == 1
    assert res1["notifications_queued"] == 1
    assert res1["evaluations_written"] == 1

    # Repeated checks must NOT increment occurrence_count or spam rule_evaluations.
    res2 = offline_checker.run_offline_check_once(factory, settings, now=now + timedelta(seconds=10))
    assert res2["incidents_opened"] == 0
    assert res2["evaluations_written"] == 1  # outcome changed matched -> suppressed

    res3 = offline_checker.run_offline_check_once(factory, settings, now=now + timedelta(seconds=20))
    assert res3["incidents_opened"] == 0
    assert res3["evaluations_written"] == 0  # outcome stayed suppressed -> no new row!

    with factory() as s:
        inc = s.scalar(select(Incident))
        assert inc is not None
        assert inc.occurrence_count == 1
        assert inc.silence_started_at is not None
        inc_id = inc.id
        notifs = s.scalars(select(Notification)).all()
        assert len(notifs) == 1
        assert notifs[0].operator_id == fleet["op_alice"].id

    # Resolve incident while device is still silent -> must NOT reopen another!
    assert client.post(f"/api/v1/incidents/{inc_id}/resolve").status_code == 200
    # Refresh API heartbeat so the check actually evaluates instead of skipping as stale.
    with factory() as s:
        hb = record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now + timedelta(seconds=30))
        hb.uptime_since = now - timedelta(minutes=5)
        s.commit()
    res4 = offline_checker.run_offline_check_once(factory, settings, now=now + timedelta(seconds=30))
    assert res4["status"] == "ok"
    assert res4["incidents_opened"] == 0

    with factory() as s:
        assert len(s.scalars(select(Incident)).all()) == 1

    # Re-open a fresh offline incident check: first let the device report again (marks online),
    # then go silent again -> NOW a second offline incident is allowed.
    r_back = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": fleet["key_north"]},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-north-01",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 22},
                }
            ]
        },
    )
    assert r_back.status_code == 202

    later = utc_now() + timedelta(minutes=3)
    with factory() as s:
        hb = record_heartbeat(s, "api", "api-1", stale_seconds=20, now=later)
        hb.uptime_since = now - timedelta(minutes=5)
        s.commit()

    res5 = offline_checker.run_offline_check_once(factory, settings, now=later)
    assert res5["incidents_opened"] == 1
    assert res5["notifications_queued"] == 1
    with factory() as s:
        assert len(s.scalars(select(Incident).where(Incident.rule_id == rule["id"])).all()) == 2


def test_device_return_marks_offline_incident_recovered_and_keeps_it_open(
    db_session, migrated_test_engine
) -> None:
    fleet = _seed_fleet(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings(heartbeat_stale_seconds=20, default_offline_after_seconds=120)
    now = utc_now()

    with factory() as s:
        hb = record_heartbeat(s, "api", "api-1", stale_seconds=20, now=now)
        hb.uptime_since = now - timedelta(minutes=5)
        s.commit()

    client.post(
        "/api/v1/rules",
        json={
            "name": "Silent 60s",
            "rule_type": "offline",
            "severity": "medium",
            "device_id": "freezer-east-01",
            "offline_after_seconds": 60,
        },
    )

    # Cold Storage East has NO assigned operator -> logs notification.no_operator, queues 0.
    res = offline_checker.run_offline_check_once(factory, settings, now=now)
    assert res["incidents_opened"] == 1
    assert res["notifications_queued"] == 0

    with factory() as s:
        assert (
            s.scalar(
                select(ActivityLog).where(ActivityLog.action == "notification.no_operator")
            )
            is not None
        )
        inc = s.scalar(select(Incident))
        assert inc is not None and inc.status == "open" and inc.recovered_at is None
        inc_id = inc.id

    # Device returns -> recovered_at set, incident stays open for operator resolution.
    resp = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": fleet["key_east"]},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "freezer-east-01",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": -18.0},
                }
            ]
        },
    )
    assert resp.status_code == 202

    with factory() as s:
        inc = s.get(Incident, inc_id)
        dev = s.get(Device, "freezer-east-01")
        assert dev.status == "online"
        assert inc.status == "open"
        assert inc.recovered_at is not None
        assert (
            s.scalar(select(ActivityLog).where(ActivityLog.action == "incident.recovered"))
            is not None
        )


def test_historical_incident_does_not_queue_notifications(
    db_session, migrated_test_engine
) -> None:
    fleet = _seed_fleet(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings(late_event_window_seconds=3600)

    rule = client.post(
        "/api/v1/rules",
        json={
            "name": "Temp > 75",
            "rule_type": "threshold",
            "severity": "high",
            "metric_key": "temperature",
            "operator": "gt",
            "threshold_value": 75.0,
        },
    ).json()

    now = utc_now()
    with factory() as s:
        s.add(
            Incident(
                rule_id=rule["id"],
                device_id="sensor-north-01",
                status="resolved",
                severity="high",
                title="Resolved alert",
                summary="Recent",
                open_key=None,
                occurrence_count=1,
                first_event_at=now - timedelta(minutes=30),
                last_event_at=now - timedelta(minutes=25),
                opened_at=now - timedelta(minutes=30),
                resolved_at=now - timedelta(minutes=20),
                updated_at=now - timedelta(minutes=20),
            )
        )
        s.commit()

    client.post(
        "/api/v1/events",
        headers={"X-Device-Key": fleet["key_north"]},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-north-01",
                    "type": "reading",
                    "occurred_at": (now - timedelta(hours=3)).isoformat(),
                    "payload": {"temperature": 95.0},
                }
            ]
        },
    )
    assert processor.process_next_event(factory, settings) == "processed"

    with factory() as s:
        assert s.scalar(select(Incident).where(Incident.title.like("[Historical] %"))) is not None
        assert s.scalars(select(Notification)).all() == []


def test_dispatcher_notifier_down_to_dead_retry_recovery_idempotency_and_stuck_reclaim(
    db_session, migrated_test_engine
) -> None:
    fleet = _seed_fleet(db_session)
    client, factory = _make_client(migrated_test_engine)

    notifier_app = create_notifier_app()
    settings = Settings(
        notifier_url="http://testserver/notify",
        notification_max_attempts=3,
        notification_retry_base_seconds=1.0,
        notification_lock_timeout_seconds=10,
    )

    client.post(
        "/api/v1/rules",
        json={
            "name": "Temp > 75",
            "rule_type": "threshold",
            "severity": "high",
            "metric_key": "temperature",
            "operator": "gt",
            "threshold_value": 75.0,
        },
    )
    client.post(
        "/api/v1/events",
        headers={"X-Device-Key": fleet["key_north"]},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-north-01",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 88.0},
                }
            ]
        },
    )
    assert processor.process_next_event(factory, settings) == "processed"

    with TestClient(notifier_app) as http_client:
        # Turn mock notifier failure mode ON.
        assert http_client.post("/admin/fail", json={"enabled": True}).status_code == 200

        # Attempts 1 & 2 -> failed with backoff.
        for expected in (1, 2):
            assert dispatcher.dispatch_next_notification(factory, settings, http_client=http_client) == "failed"
            with factory() as s:
                n = s.scalar(select(Notification))
                assert n.status == "failed" and n.attempt_count == expected
                assert n.next_retry_at is not None
                n.next_retry_at = utc_now() - timedelta(seconds=1)
                s.commit()

        # Attempt 3 -> dead.
        assert dispatcher.dispatch_next_notification(factory, settings, http_client=http_client) == "dead"
        dead_notifs = client.get("/api/v1/notifications?status=dead").json()
        assert len(dead_notifs) == 1
        notif_id = dead_notifs[0]["id"]
        idem_key = dead_notifs[0]["idempotency_key"]

        # Recover notifier and manually retry the dead notification.
        assert http_client.post("/admin/fail", json={"enabled": False}).status_code == 200
        retried = client.post(f"/api/v1/notifications/{notif_id}/retry")
        assert retried.status_code == 200 and retried.json()["status"] == "pending"

        assert dispatcher.dispatch_next_notification(factory, settings, http_client=http_client) == "sent"

        # Sending the exact same idempotency key again is ignored as duplicate by notifier.
        dup_resp = http_client.post(
            "/notify",
            headers={"Idempotency-Key": idem_key},
            json={"test": True},
        )
        assert dup_resp.status_code == 200
        assert dup_resp.json()["status"] == "duplicate"
        deliveries = http_client.get("/admin/deliveries").json()
        assert deliveries["count"] == 1
        assert deliveries["duplicate_requests"] == 1

        # Simulate stuck 'sending' lock older than lock timeout -> reclaim makes it retryable.
        with factory() as s:
            n = s.get(Notification, notif_id)
            n.status = "sending"
            n.locked_at = utc_now() - timedelta(seconds=30)
            n.locked_by = "crashed-worker"
            s.commit()

        reclaimed = dispatcher.reclaim_stuck_notifications(factory, settings)
        assert reclaimed == 1
        with factory() as s:
            n = s.get(Notification, notif_id)
            assert n.status == "failed" and n.locked_at is None
        assert dispatcher.dispatch_next_notification(factory, settings, http_client=http_client) == "sent"
        assert http_client.get("/admin/deliveries").json()["count"] == 1


def test_seed_assigns_operator_to_every_location_idempotently(
    db_session, migrated_test_engine, monkeypatch
) -> None:
    from scripts import seed as seed_module

    factory = create_session_factory(migrated_test_engine)
    monkeypatch.setattr(seed_module, "get_session_factory", lambda: factory)

    first_keys = seed_module.seed()
    assert "freezer-east-01" in first_keys

    # Second run is idempotent and generates no new keys.
    second_keys = seed_module.seed()
    assert second_keys == {}

    with factory() as s:
        locations = s.scalars(select(Location)).all()
        assert len(locations) == len(seed_module.LOCATIONS)
        for loc in locations:
            assigned = s.scalars(
                select(Operator)
                .join(OperatorLocation, OperatorLocation.operator_id == Operator.id)
                .where(OperatorLocation.location_id == loc.id, Operator.is_active.is_(True))
            ).all()
            assert len(assigned) >= 1, f"Location {loc.code} has no active operator assigned"
