"""Integration tests for dashboard read APIs and SSE change_feed overlap deduplication."""

from __future__ import annotations

import uuid
from collections import deque

import pytest
from fastapi.testclient import TestClient

from backend.app.api.stream import read_change_feed_batch
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Location,
    Operator,
    RejectedEvent,
    Rule,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.session import create_session_factory, get_db
from backend.app.main import app


def _seed_dashboard_data(db_session):
    now = utc_now()
    loc = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    op = Operator(name="Alice", email="alice@test.local", is_active=True, created_at=now)
    db_session.add_all([loc, op])
    db_session.flush()

    raw_key = generate_api_key()
    dev = Device(
        id="sensor-ui-01",
        name="UI Sensor",
        location_id=loc.id,
        device_type="temperature_sensor",
        api_key_hash=hash_api_key(raw_key),
        status="online",
        last_seen_at=now,
        created_at=now,
        updated_at=now,
    )
    db_session.add(dev)
    db_session.flush()

    evt = Event(
        event_id=str(uuid.uuid4()),
        device_id=dev.id,
        type="reading",
        occurred_at=now,
        received_at=now,
        payload={"temperature": 23.4},
        status="pending",
    )
    rej = RejectedEvent(
        device_id=dev.id,
        event_id="bad",
        reason="invalid uuid",
        received_at=now,
    )
    act = ActivityLog(
        category="device",
        action="device.online",
        entity_type="device",
        entity_id=dev.id,
        device_id=dev.id,
        actor_type="device",
        actor_id=dev.id,
        summary="Device came online.",
        created_at=now,
    )
    db_session.add_all([evt, rej, act])
    db_session.commit()
    return dev, op, loc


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


def test_dashboard_read_apis(db_session, migrated_test_engine) -> None:
    _seed_dashboard_data(db_session)
    client, _ = _make_client(migrated_test_engine)

    ov = client.get("/api/v1/overview")
    assert ov.status_code == 200
    data = ov.json()
    assert data["devices"]["total"] == 1
    assert data["devices"]["online"] == 1
    assert data["events"]["pending"] == 1
    assert data["events"]["rejected"] == 1
    assert data["events"]["oldest_pending_age_seconds"] is not None

    devs = client.get("/api/v1/devices").json()
    assert len(devs) == 1 and devs[0]["location_code"] == "warehouse-north"

    evts = client.get("/api/v1/events/recent").json()
    assert len(evts) == 1 and evts[0]["device_id"] == "sensor-ui-01"

    rejs = client.get("/api/v1/events/rejected").json()
    assert len(rejs) == 1 and rejs[0]["reason"] == "invalid uuid"

    acts = client.get("/api/v1/activity").json()
    assert len(acts) == 1 and acts[0]["action"] == "device.online"

    ops = client.get("/api/v1/operators").json()
    assert len(ops) == 1 and ops[0]["name"] == "Alice"
    assert "password_hash" not in ops[0]

    locs = client.get("/api/v1/locations").json()
    assert len(locs) == 1 and locs[0]["code"] == "warehouse-north"


def test_change_feed_out_of_order_commits_delivered_once_without_duplicates(
    db_session, migrated_test_engine
) -> None:
    factory = create_session_factory(migrated_test_engine)
    now = utc_now()

    # Simulate two transactions committing out of AUTO_INCREMENT ID order:
    # row 101 stays uncommitted while row 102 commits first, then 101 commits.
    with factory() as s:
        s.add(
            ChangeFeed(
                id=102,
                entity_type="event",
                entity_id="evt-102",
                action="created",
                payload={"seq": 102},
                created_at=now,
            )
        )
        s.commit()

    seen_ids: set[int] = set()
    seen_order: deque[int] = deque()

    # Poll 1: sees only ID 102, advances cursor to 102.
    with factory() as s:
        batch1, cursor = read_change_feed_batch(
            s, cursor=100, overlap_window=50, seen_ids=seen_ids, seen_order=seen_order
        )
    assert [item["id"] for item in batch1] == [102]
    assert cursor == 102

    # Now delayed transaction commits ID 101 (smaller than cursor=102!).
    with factory() as s:
        s.add(
            ChangeFeed(
                id=101,
                entity_type="event",
                entity_id="evt-101",
                action="created",
                payload={"seq": 101},
                created_at=now,
            )
        )
        s.commit()

    # Poll 2: overlap window re-reads > 52, delivers 101, and does NOT duplicate 102!
    with factory() as s:
        batch2, cursor2 = read_change_feed_batch(
            s, cursor=cursor, overlap_window=50, seen_ids=seen_ids, seen_order=seen_order
        )
    assert [item["id"] for item in batch2] == [101]
    assert cursor2 == 102

    # Poll 3: nothing new emitted.
    with factory() as s:
        batch3, cursor3 = read_change_feed_batch(
            s, cursor=cursor2, overlap_window=50, seen_ids=seen_ids, seen_order=seen_order
        )
    assert batch3 == []
    assert cursor3 == 102


def test_rule_evaluations_api_returns_all_outcomes_and_filters(
    db_session, migrated_test_engine
) -> None:
    dev, _, _ = _seed_dashboard_data(db_session)
    client, factory = _make_client(migrated_test_engine)
    now = utc_now()

    with factory() as s:
        rule = Rule(
            name="Temp > 75",
            rule_type="threshold",
            severity="high",
            metric_key="temperature",
            operator="gt",
            threshold_value=75.0,
            created_at=now,
            updated_at=now,
        )
        s.add(rule)
        s.flush()
        evt_rows = s.query(Event).all()
        evt_pk = evt_rows[0].id
        s.add_all(
            [
                RuleEvaluation(
                    event_id=evt_pk,
                    rule_id=rule.id,
                    device_id=dev.id,
                    incident_id=None,
                    outcome="not_matched",
                    reason="temperature=23.4 did not satisfy > 75.0.",
                    evaluated_at=now,
                ),
                RuleEvaluation(
                    event_id=None,
                    rule_id=rule.id,
                    device_id=dev.id,
                    incident_id=None,
                    outcome="suppressed",
                    reason="Silent check suppressed.",
                    evaluated_at=now,
                ),
            ]
        )
        s.commit()
        rule_id = rule.id

    all_evals = client.get("/api/v1/rules/evaluations").json()
    assert len(all_evals) == 2
    assert {e["outcome"] for e in all_evals} == {"not_matched", "suppressed"}

    by_evt = client.get(f"/api/v1/rules/evaluations?event_id={evt_pk}").json()
    assert len(by_evt) == 1
    assert by_evt[0]["outcome"] == "not_matched"
    assert "did not satisfy" in by_evt[0]["reason"]

    by_outcome = client.get(
        f"/api/v1/rules/evaluations?rule_id={rule_id}&outcome=suppressed"
    ).json()
    assert len(by_outcome) == 1 and by_outcome[0]["event_id"] is None
