"""Phase 7 failure, restart, outage/recovery, reconnection, and observability tests.

All DB tests run strictly against TEST_DATABASE_URL. Outage tests point a separate
engine at an unreachable localhost port (never stopping the host MySQL service or
touching the main database).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import uuid
from collections import deque
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.api import health as health_api
from backend.app.api.stream import read_change_feed_batch
from backend.app.core.config import Settings
from backend.app.core.logging import JsonFormatter
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ChangeFeed,
    Device,
    Event,
    Heartbeat,
    Incident,
    Location,
    Notification,
    Operator,
    OperatorLocation,
    Rule,
    utc_now,
)
from backend.app.db.session import build_engine, check_db_ready, create_session_factory, get_db
from backend.app.main import app
from backend.app.services.heartbeats import (
    cleanup_old_heartbeats,
    mark_heartbeat_down,
    record_heartbeat,
    serialize_heartbeats,
)
from backend.app.workers import offline_checker, processor
from simulator.client import SimulatorClient, make_normal_event

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _seed_basic(db_session):
    now = utc_now()
    loc = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    op = Operator(name="Alice", email="alice@p7.local", webhook_target="op:alice", is_active=True, created_at=now)
    db_session.add_all([loc, op])
    db_session.flush()
    db_session.add(OperatorLocation(operator_id=op.id, location_id=loc.id))

    raw_key = generate_api_key()
    dev = Device(
        id="sensor-p7-01",
        name="Phase 7 Sensor",
        location_id=loc.id,
        device_type="temperature_sensor",
        api_key_hash=hash_api_key(raw_key),
        status="online",
        last_seen_at=now - timedelta(minutes=10),
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(minutes=10),
    )
    db_session.add(dev)
    db_session.commit()
    return loc, op, dev, raw_key


def _make_client(engine):
    factory = create_session_factory(engine)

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


def test_heartbeats_effective_status_down_on_stop_and_cleanup(
    db_session, migrated_test_engine
) -> None:
    factory = create_session_factory(migrated_test_engine)
    now = utc_now()

    with factory() as s:
        record_heartbeat(s, "api", "fresh:1", stale_seconds=20, now=now - timedelta(seconds=5))
        record_heartbeat(s, "worker-processor", "stale:2", stale_seconds=20, now=now - timedelta(seconds=30))
        record_heartbeat(s, "worker-offline", "dead:3", stale_seconds=20, now=now - timedelta(seconds=90))
        record_heartbeat(s, "api", "stopped:4", stale_seconds=20, now=now - timedelta(seconds=2))
        mark_heartbeat_down(s, "api", "stopped:4", now=now - timedelta(seconds=1))
        record_heartbeat(s, "worker-dispatcher", "ancient:5", stale_seconds=20, now=now - timedelta(seconds=600))
        s.commit()

    with factory() as s:
        rows = {
            f"{r['component']}:{r['instance_id']}": r
            for r in serialize_heartbeats(s, stale_seconds=20, now=now)
        }
        assert rows["api:fresh:1"]["status"] == "up"
        assert rows["worker-processor:stale:2"]["status"] == "stale"
        assert rows["worker-offline:dead:3"]["status"] == "down"
        assert rows["api:stopped:4"]["status"] == "down"

        deleted = cleanup_old_heartbeats(s, max_age_seconds=300, now=now)
        s.commit()
        assert deleted == 1
        assert s.get(Heartbeat, ("worker-dispatcher", "ancient:5")) is None


def test_incident_detail_includes_notification_status(
    db_session, migrated_test_engine
) -> None:
    _, op, dev, raw_key = _seed_basic(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings()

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
        headers={"X-Device-Key": raw_key},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": dev.id,
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 88.0},
                }
            ]
        },
    )
    assert processor.process_next_event(factory, settings) == "processed"

    inc_id = client.get("/api/v1/incidents").json()[0]["id"]
    with factory() as s:
        notif = s.scalar(select(Notification).where(Notification.incident_id == inc_id))
        assert notif is not None
        notif.attempt_count = 2
        notif.status = "failed"
        notif.last_error = "Notifier returned HTTP 503"
        s.commit()

    detail = client.get(f"/api/v1/incidents/{inc_id}").json()
    assert len(detail["notifications"]) == 1
    n = detail["notifications"][0]
    assert n["operator_id"] == op.id
    assert n["operator_name"] == "Alice"
    assert n["status"] == "failed"
    assert n["attempt_count"] == 2
    assert "503" in n["last_error"]


def test_combined_api_and_offline_checker_restart_causes_no_false_alarm(
    db_session, migrated_test_engine
) -> None:
    """Reproduces the real incident #4 restart timing bug and verifies it is fixed."""
    _, _, dev, _ = _seed_basic(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings(heartbeat_stale_seconds=20, default_offline_after_seconds=120)
    now = utc_now()

    client.post(
        "/api/v1/rules",
        json={
            "name": "Device Silent 2 Minutes",
            "rule_type": "offline",
            "severity": "medium",
            "offline_after_seconds": 120,
        },
    )

    # Old API ran for 9 minutes, stopped 17s ago (still inside stale_seconds=20),
    # and was gracefully marked down.
    with factory() as s:
        old_hb = record_heartbeat(
            s, "api", "host:old-pid", stale_seconds=20, now=now - timedelta(seconds=17)
        )
        old_hb.uptime_since = now - timedelta(minutes=9)
        mark_heartbeat_down(s, "api", "host:old-pid", now=now - timedelta(seconds=17))
        s.commit()

    # Case A: checker runs before new API beats -> old row is 'down', so skip.
    res_skip = offline_checker.run_offline_check_once(
        factory, settings, now=now, checker_uptime_since=now
    )
    assert res_skip["status"] == "skipped_stale_heartbeat"

    # Case B: Even if old API was hard-killed (left status='up' 17s ago),
    # freshly restarted offline_checker passes checker_uptime_since=now -> ZERO false alarms!
    with factory() as s:
        old = s.get(Heartbeat, ("api", "host:old-pid"))
        old.status = "up"
        old.last_heartbeat_at = now - timedelta(seconds=17)
        s.commit()

    res_safe = offline_checker.run_offline_check_once(
        factory, settings, now=now, checker_uptime_since=now
    )
    assert res_safe["status"] == "ok"
    assert res_safe["devices_marked_offline"] == 0
    assert res_safe["incidents_opened"] == 0
    with factory() as s:
        assert s.get(Device, dev.id).status == "online"
        assert s.scalars(select(Incident)).all() == []


def test_real_unreachable_mysql_outage_and_recovery_without_burning_attempts(
    db_session, migrated_test_engine, monkeypatch, tmp_path: Path
) -> None:
    _, _, dev, raw_key = _seed_basic(db_session)
    # Seed one pending event on the real test DB before the simulated outage.
    good_factory = create_session_factory(migrated_test_engine)
    with good_factory() as s:
        s.add(
            Event(
                event_id=str(uuid.uuid4()),
                device_id=dev.id,
                type="reading",
                occurred_at=utc_now(),
                received_at=utc_now(),
                payload={"temperature": 22.0},
                status="pending",
                attempt_count=0,
            )
        )
        s.commit()

    # Point a separate engine at a closed localhost port (does NOT touch host MySQL!).
    dead_settings = Settings(db_connect_timeout_seconds=1)
    dead_engine = build_engine(
        "mysql+pymysql://root:bad@127.0.0.1:33999/nope?charset=utf8mb4", dead_settings
    )
    dead_factory = create_session_factory(dead_engine)

    try:
        # Readiness probe fails when MySQL is unreachable.
        monkeypatch.setattr(health_api, "check_db_ready", lambda: check_db_ready(dead_engine))
        outage_client, _ = _make_client(dead_engine)
        assert outage_client.get("/health/ready").status_code == 503

        # Ingestion returns 503 and simulator keeps its disk buffer.
        sim = SimulatorClient(
            api_url="http://testserver",
            device_keys={dev.id: raw_key},
            buffer_dir=tmp_path / "buf",
        )
        sim.enqueue(dev.id, [make_normal_event(dev.id)])
        res_outage = sim.flush_device(dev.id, http_client=outage_client, now_monotonic=10.0)
        assert res_outage.status == "server_unavailable"
        assert res_outage.remaining_buffered == 1

        # Worker returns db_unavailable without consuming attempt_count.
        assert processor.process_next_event(dead_factory, dead_settings) == "db_unavailable"
    finally:
        dead_engine.dispose()

    # Recovery: restore real test DB; buffered event delivers & pending event still has 0 attempts.
    monkeypatch.setattr(health_api, "check_db_ready", lambda: check_db_ready(migrated_test_engine))
    recovered_client, _ = _make_client(migrated_test_engine)
    assert recovered_client.get("/health/ready").status_code == 200
    res_rec = sim.flush_device(dev.id, http_client=recovered_client, now_monotonic=20.0)
    assert res_rec.status == "ok" and res_rec.accepted == 1 and res_rec.remaining_buffered == 0

    with good_factory() as s:
        events = s.scalars(select(Event)).all()
        assert len(events) == 2
        assert all(e.attempt_count == 0 for e in events)

    assert processor.process_next_event(good_factory, Settings()) == "processed"
    assert processor.process_next_event(good_factory, Settings()) == "processed"

    with good_factory() as s:
        assert all(e.status == "done" for e in s.scalars(select(Event)).all())


def test_worker_crash_and_restart_processes_remaining_events(
    db_session, migrated_test_engine, test_database_url: str
) -> None:
    _, _, dev, raw_key = _seed_basic(db_session)
    client, factory = _make_client(migrated_test_engine)

    # Override ONLY the child worker's DATABASE_URL to point at the test database.
    env = os.environ.copy()
    env["DATABASE_URL"] = test_database_url
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["WORKER_POLL_INTERVAL_SECONDS"] = "0.2"
    env["PYTHONUNBUFFERED"] = "1"

    def _spawn_worker() -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "backend.app.workers.processor"],
            cwd=PROJECT_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    w1 = _spawn_worker()
    try:
        r1 = client.post(
            "/api/v1/events",
            headers={"X-Device-Key": raw_key},
            json={"events": [make_normal_event(dev.id)]},
        )
        assert r1.status_code == 202 and r1.json()["accepted"] == 1
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            with factory() as s:
                done = s.scalars(select(Event).where(Event.status == "done")).all()
                if len(done) == 1:
                    break
            time.sleep(0.2)
    finally:
        w1.kill()
        w1.communicate(timeout=5)

    # Enqueue a second event while worker is dead.
    r2 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": raw_key},
        json={"events": [make_normal_event(dev.id)]},
    )
    assert r2.status_code == 202 and r2.json()["accepted"] == 1

    # Restart worker and verify it picks up the pending event cleanly.
    w2 = _spawn_worker()
    w2_out = ""
    w2_err = ""
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            with factory() as s:
                done = s.scalars(select(Event).where(Event.status == "done")).all()
                if len(done) == 2:
                    break
            time.sleep(0.2)
    finally:
        w2.terminate()
        try:
            w2_out, w2_err = w2.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            w2.kill()
            w2_out, w2_err = w2.communicate(timeout=2)

    with factory() as s:
        events = s.scalars(select(Event)).all()
        assert len(events) == 2
        assert all(e.status == "done" for e in events), (
            f"Worker failed to finish all events: {[(e.id, e.status, e.last_error) for e in events]} "
            f"stdout={w2_out} stderr={w2_err}"
        )


def test_stream_reconnect_resumes_from_last_event_id_without_gaps_or_duplicates(
    db_session, migrated_test_engine
) -> None:
    factory = create_session_factory(migrated_test_engine)
    now = utc_now()
    with factory() as s:
        s.add_all(
            [
                ChangeFeed(id=1, entity_type="event", entity_id="e1", action="created", payload={}, created_at=now),
                ChangeFeed(id=2, entity_type="event", entity_id="e2", action="created", payload={}, created_at=now),
            ]
        )
        s.commit()

    # Initial reader receives up to cursor=2.
    seen_ids: set[int] = set()
    seen_order: deque[int] = deque()
    with factory() as s:
        b1, cursor = read_change_feed_batch(s, cursor=0, overlap_window=50, seen_ids=seen_ids, seen_order=seen_order)
    assert [x["id"] for x in b1] == [1, 2]
    assert cursor == 2

    # Client disconnects; rows 3 and 4 commit while offline.
    with factory() as s:
        s.add_all(
            [
                ChangeFeed(id=3, entity_type="event", entity_id="e3", action="created", payload={}, created_at=now),
                ChangeFeed(id=4, entity_type="event", entity_id="e4", action="created", payload={}, created_at=now),
            ]
        )
        s.commit()

    # Reconnect resuming from last_event_id=2 (fresh overlap read, skipping already seen 1 & 2).
    with factory() as s:
        b2, cursor2 = read_change_feed_batch(s, cursor=cursor, overlap_window=50, seen_ids=seen_ids, seen_order=seen_order)
    assert [x["id"] for x in b2] == [3, 4]
    assert cursor2 == 4


def test_metrics_endpoint_and_no_secrets_in_structured_logs(
    db_session, migrated_test_engine, caplog
) -> None:
    _, _, dev, raw_key = _seed_basic(db_session)
    client, factory = _make_client(migrated_test_engine)
    now = utc_now()

    with factory() as s:
        record_heartbeat(s, "api", "m:1", stale_seconds=20, now=now)
        record_heartbeat(s, "worker-processor", "m:2", stale_seconds=20, now=now - timedelta(seconds=45))
        s.add(
            Event(
                event_id=str(uuid.uuid4()),
                device_id=dev.id,
                type="reading",
                occurred_at=now,
                received_at=now - timedelta(seconds=12),
                payload={"temperature": 20},
                status="pending",
            )
        )
        s.commit()

    # Attach a dedicated JSON handler because create_app() clears root handlers.
    import io

    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter())
    ing_logger = logging.getLogger("backend.app.services.ingestion")
    prev_level = ing_logger.level
    ing_logger.setLevel(logging.INFO)
    ing_logger.addHandler(handler)
    try:
        reg = client.post(
            "/api/v1/devices",
            json={
                "id": "sensor-log-check",
                "name": "Log Check",
                "location_code": "warehouse-north",
                "device_type": "sensor",
            },
        )
        assert reg.status_code == 201
        new_key = reg.json()["api_key"]

        evt_id = str(uuid.uuid4())
        ing = client.post(
            "/api/v1/events",
            headers={"X-Device-Key": raw_key},
            json={
                "events": [
                    {
                        "event_id": evt_id,
                        "device_id": dev.id,
                        "type": "reading",
                        "occurred_at": now.isoformat(),
                        "payload": {"temperature": 22.0},
                    }
                ]
            },
        )
        assert ing.status_code == 202
    finally:
        ing_logger.removeHandler(handler)
        ing_logger.setLevel(prev_level)

    raw_output = buf.getvalue()
    assert raw_key not in raw_output
    assert new_key not in raw_output
    assert "mysql+pymysql://" not in raw_output

    parsed_logs = [json.loads(line) for line in raw_output.splitlines() if line.strip()]
    assert any(entry.get("device_id") == dev.id for entry in parsed_logs), f"raw_output={raw_output!r}"
    assert any(entry.get("request_id") for entry in parsed_logs), f"raw_output={raw_output!r}"

    m = client.get("/metrics")
    assert m.status_code == 200
    data = m.json()
    assert data["backlog"]["pending_events"] == 2
    assert data["backlog"]["oldest_pending_age_seconds"] is not None
    assert data["backlog"]["oldest_pending_age_seconds"] >= 10
    assert "dead_events" in data["failures"]
    assert "rejected_events" in data["failures"]
    assert "sent" in data["notifications"]
    hb_statuses = {f"{h['component']}:{h['instance_id']}": h["status"] for h in data["heartbeats"]}
    assert hb_statuses["api:m:1"] == "up"
    assert hb_statuses["worker-processor:m:2"] == "stale"
