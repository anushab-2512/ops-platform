"""Integration tests for POST /api/v1/events and POST /api/v1/devices on real MySQL."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from backend.app.api import devices as devices_api
from backend.app.api import ingest as ingest_api
from backend.app.core.config import Settings
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Location,
    RejectedEvent,
    utc_now,
)
from backend.app.db.session import create_session_factory, get_db
from backend.app.main import app


def _seed_devices(db_session) -> tuple[Location, dict[str, tuple[Device, str]]]:
    now = utc_now()
    loc = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    db_session.add(loc)
    db_session.flush()

    created: dict[str, tuple[Device, str]] = {}
    for dev_id in ("sensor-a", "sensor-b"):
        raw_key = generate_api_key()
        dev = Device(
            id=dev_id,
            name=dev_id,
            location_id=loc.id,
            device_type="temperature_sensor",
            api_key_hash=hash_api_key(raw_key),
            status="unknown",
            created_at=now,
            updated_at=now,
        )
        db_session.add(dev)
        created[dev_id] = (dev, raw_key)
    db_session.commit()
    return loc, created


def _make_client(migrated_test_engine, settings_override: Settings | None = None):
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


def test_register_device_and_ingest_with_returned_key(db_session, migrated_test_engine) -> None:
    _seed_devices(db_session)
    client, factory = _make_client(migrated_test_engine)

    resp = client.post(
        "/api/v1/devices",
        json={
            "id": "sensor-new-01",
            "name": "New Sensor",
            "location_code": "warehouse-north",
            "device_type": "temperature_sensor",
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["id"] == "sensor-new-01"
    assert data["status"] == "unknown"
    assert data["api_key"].startswith("ops_")

    # Duplicate ID returns 409; unknown location returns 404.
    dup = client.post(
        "/api/v1/devices",
        json={
            "id": "sensor-new-01",
            "name": "Duplicate",
            "location_code": "warehouse-north",
            "device_type": "temperature_sensor",
        },
    )
    assert dup.status_code == 409

    bad_loc = client.post(
        "/api/v1/devices",
        json={
            "id": "sensor-bad-loc",
            "name": "Bad Loc",
            "location_code": "no-such-location",
            "device_type": "temperature_sensor",
        },
    )
    assert bad_loc.status_code == 404

    # Returned plaintext key is NOT stored; hash works for ingestion.
    with factory() as s:
        saved = s.get(Device, "sensor-new-01")
        assert saved is not None
        assert saved.api_key_hash == hash_api_key(data["api_key"])
        assert saved.api_key_hash != data["api_key"]
        assert (
            s.scalar(select(ActivityLog).where(ActivityLog.action == "device.registered"))
            is not None
        )
        assert (
            s.scalar(select(ChangeFeed).where(ChangeFeed.entity_id == "sensor-new-01"))
            is not None
        )

    ingest = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": data["api_key"]},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-new-01",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 21.5},
                }
            ]
        },
    )
    assert ingest.status_code == 202
    assert ingest.json()["accepted"] == 1


def test_missing_or_wrong_key_returns_401_without_storing_payload(
    db_session, migrated_test_engine
) -> None:
    _seed_devices(db_session)
    client, factory = _make_client(migrated_test_engine)
    secret_payload = {"events": [{"secret": "do-not-store"}]}

    r1 = client.post("/api/v1/events", json=secret_payload)
    r2 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": "ops_wrong_key"},
        json=secret_payload,
    )
    assert r1.status_code == 401
    assert r2.status_code == 401

    with factory() as s:
        rows = s.scalars(select(RejectedEvent)).all()
        assert len(rows) == 2
        for row in rows:
            assert row.device_id is None
            assert row.raw_payload is None
            assert row.raw_body is None
            assert row.is_truncated is False


def test_invalid_json_and_oversized_requests(db_session, migrated_test_engine, monkeypatch) -> None:
    _, devices = _seed_devices(db_session)
    _, key_a = devices["sensor-a"]
    cfg = Settings(
        max_request_bytes=1024,
        max_batch_size=2,
        max_rejected_payload_bytes=100,
    )
    monkeypatch.setattr(ingest_api, "get_settings", lambda: cfg)
    client, factory = _make_client(migrated_test_engine)

    # Invalid JSON -> 400 and bounded raw_body stored for authenticated device.
    bad_json = b"{not valid json" + b"x" * 200
    r_bad = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a, "Content-Type": "application/json"},
        content=bad_json,
    )
    assert r_bad.status_code == 400

    with factory() as s:
        rej = s.scalar(select(RejectedEvent))
        assert rej is not None
        assert rej.device_id == "sensor-a"
        assert rej.raw_body is not None
        assert len(rej.raw_body) == 100
        assert rej.is_truncated is True

    # Missing events list -> 400.
    r_shape = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={"not_events": []},
    )
    assert r_shape.status_code == 400

    # Oversized request body -> 413.
    r_big_body = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a, "Content-Type": "application/json"},
        content=b'{"events":[]}' + b" " * 1100,
    )
    assert r_big_body.status_code == 413

    # Oversized batch -> 413.
    now_iso = utc_now().isoformat()
    r_big_batch = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": now_iso,
                    "payload": {"i": i},
                }
                for i in range(3)
            ]
        },
    )
    assert r_big_batch.status_code == 413


def test_per_event_validation_mismatch_future_skew_and_batch_dedup(
    db_session, migrated_test_engine, monkeypatch
) -> None:
    _, devices = _seed_devices(db_session)
    _, key_a = devices["sensor-a"]
    cfg = Settings(max_rejected_payload_bytes=200)
    monkeypatch.setattr(ingest_api, "get_settings", lambda: cfg)
    client, factory = _make_client(migrated_test_engine)

    now = utc_now()
    dup_id = str(uuid.uuid4())
    ok_id = str(uuid.uuid4())
    future_id = str(uuid.uuid4())
    mismatch_id = str(uuid.uuid4())
    naive_id = str(uuid.uuid4())

    resp = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": dup_id,
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": now.isoformat(),
                    "payload": {"temperature": 20},
                },
                {
                    "event_id": dup_id,
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": now.isoformat(),
                    "payload": {"temperature": 20},
                },
                {
                    "event_id": mismatch_id,
                    "device_id": "sensor-b",
                    "type": "reading",
                    "occurred_at": now.isoformat(),
                    "payload": {"temperature": 21},
                },
                {
                    "event_id": future_id,
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": (now + timedelta(minutes=6)).isoformat(),
                    "payload": {"temperature": 22},
                },
                {
                    "event_id": naive_id,
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": now.replace(tzinfo=None).isoformat(),
                    "payload": {"temperature": 23},
                },
                {
                    "event_id": ok_id,
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": (now + timedelta(minutes=4)).isoformat(),
                    "payload": {"temperature": 24, "note": "x" * 300},
                },
                {
                    "event_id": "not-a-uuid",
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": now.isoformat(),
                    "payload": {"big": "y" * 300},
                },
            ]
        },
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] == 2
    assert body["duplicate"] == 1
    assert body["rejected"] == 4

    by_idx = {item["index"]: item for item in body["results"]}
    assert by_idx[0]["status"] == "accepted"
    assert by_idx[1]["status"] == "duplicate"
    assert by_idx[2]["status"] == "rejected"
    assert "does not match" in by_idx[2]["reason"]
    assert by_idx[3]["status"] == "rejected"
    assert "future" in by_idx[3]["reason"]
    assert by_idx[4]["status"] == "rejected"
    assert "timezone" in by_idx[4]["reason"]
    assert by_idx[5]["status"] == "accepted"
    assert by_idx[6]["status"] == "rejected"

    with factory() as s:
        events = s.scalars(select(Event)).all()
        assert len(events) == 2
        rejs = s.scalars(select(RejectedEvent).order_by(RejectedEvent.id)).all()
        assert len(rejs) == 4
        # Oversized rejected event payload is truncated.
        bad_uuid_rej = next(r for r in rejs if r.event_id == "not-a-uuid")
        assert bad_uuid_rej.is_truncated is True
        assert bad_uuid_rej.raw_payload is None
        assert bad_uuid_rej.raw_body is not None


def test_concurrent_duplicate_requests(db_session, migrated_test_engine) -> None:
    _, devices = _seed_devices(db_session)
    _, key_a = devices["sensor-a"]
    factory = create_session_factory(migrated_test_engine)

    def _override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    shared_event_id = str(uuid.uuid4())
    payload = {
        "events": [
            {
                "event_id": shared_event_id,
                "device_id": "sensor-a",
                "type": "reading",
                "occurred_at": utc_now().isoformat(),
                "payload": {"temperature": 31.2},
            }
        ]
    }

    def _send(_):
        with TestClient(app) as client:
            return client.post(
                "/api/v1/events",
                headers={"X-Device-Key": key_a},
                json=payload,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(_send, range(2)))

    assert all(r.status_code == 202 for r in responses)
    total_accepted = sum(r.json()["accepted"] for r in responses)
    total_duplicate = sum(r.json()["duplicate"] for r in responses)
    assert total_accepted == 1
    assert total_duplicate == 1

    with factory() as s:
        assert len(s.scalars(select(Event)).all()) == 1


def test_older_event_does_not_overwrite_newer_device_state_and_logs_transitions(
    db_session, migrated_test_engine
) -> None:
    _, devices = _seed_devices(db_session)
    _, key_a = devices["sensor-a"]
    client, factory = _make_client(migrated_test_engine)

    now = utc_now()
    t_newer = now - timedelta(minutes=10)
    t_older = now - timedelta(minutes=60)

    r1 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": t_newer.isoformat(),
                    "payload": {"temperature": 50.0},
                }
            ]
        },
    )
    assert r1.status_code == 202
    assert r1.json()["accepted"] == 1

    # Send an older event next; device stays online, last_event_at and last_payload stay newer.
    r2 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": t_older.isoformat(),
                    "payload": {"temperature": 12.0},
                }
            ]
        },
    )
    assert r2.status_code == 202
    assert r2.json()["accepted"] == 1

    with factory() as s:
        dev = s.get(Device, "sensor-a")
        assert dev is not None
        assert dev.status == "online"
        assert dev.last_seen_at is not None
        assert dev.last_event_at == t_newer
        assert dev.last_payload == {"temperature": 50.0}

        # Only ONE status transition activity row (unknown -> online).
        online_logs = s.scalars(
            select(ActivityLog).where(
                ActivityLog.device_id == "sensor-a",
                ActivityLog.action == "device.online",
            )
        ).all()
        assert len(online_logs) == 1

        status_changes = s.scalars(
            select(ChangeFeed).where(
                ChangeFeed.entity_type == "device",
                ChangeFeed.entity_id == "sensor-a",
                ChangeFeed.action == "status_changed",
            )
        ).all()
        assert len(status_changes) == 1

        # Simulate device having been marked offline, then returning online.
        dev.status = "offline"
        s.commit()

    r3 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": (now - timedelta(minutes=30)).isoformat(),
                    "payload": {"temperature": 18.0},
                }
            ]
        },
    )
    assert r3.status_code == 202
    assert r3.json()["accepted"] == 1

    with factory() as s:
        dev = s.get(Device, "sensor-a")
        assert dev is not None
        assert dev.status == "online"
        # Older recovery event must still not overwrite newer last_event_at/last_payload.
        assert dev.last_event_at == t_newer
        assert dev.last_payload == {"temperature": 50.0}

        online_logs = s.scalars(
            select(ActivityLog).where(
                ActivityLog.device_id == "sensor-a",
                ActivityLog.action == "device.online",
            )
        ).all()
        assert len(online_logs) == 2

        status_changes = s.scalars(
            select(ChangeFeed).where(
                ChangeFeed.entity_type == "device",
                ChangeFeed.entity_id == "sensor-a",
                ChangeFeed.action == "status_changed",
            )
        ).all()
        assert len(status_changes) == 2

        # All three accepted events appear in change_feed.
        event_changes = s.scalars(
            select(ChangeFeed).where(ChangeFeed.entity_type == "event")
        ).all()
        assert len(event_changes) == 3


def test_backlog_limit_returns_429_with_retry_after(
    db_session, migrated_test_engine, monkeypatch
) -> None:
    _, devices = _seed_devices(db_session)
    _, key_a = devices["sensor-a"]
    cfg = Settings(max_pending_backlog=1, backlog_retry_after_seconds=7)
    monkeypatch.setattr(ingest_api, "get_settings", lambda: cfg)
    client, _ = _make_client(migrated_test_engine)

    r1 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 25},
                }
            ]
        },
    )
    assert r1.status_code == 202

    r2 = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key_a},
        json={
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "sensor-a",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 26},
                }
            ]
        },
    )
    assert r2.status_code == 429
    assert r2.headers.get("Retry-After") == "7"


def test_database_down_returns_503(migrated_test_engine, monkeypatch) -> None:
    class _BrokenSession:
        def scalar(self, *args, **kwargs):
            raise OperationalError("SELECT", {}, Exception("db down"))

        def rollback(self):
            pass

        def close(self):
            pass

    def _override_broken_db():
        yield _BrokenSession()

    app.dependency_overrides[get_db] = _override_broken_db
    client = TestClient(app)

    r_ingest = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": "ops_any"},
        json={"events": []},
    )
    assert r_ingest.status_code == 503

    r_dev = client.post(
        "/api/v1/devices",
        json={
            "id": "dev-db-down",
            "name": "DB Down",
            "location_code": "warehouse-north",
            "device_type": "sensor",
        },
    )
    assert r_dev.status_code == 503
    assert devices_api.router is not None
