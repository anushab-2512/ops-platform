"""Integration tests for event processor worker, rules, and incidents on real MySQL."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from backend.app.api import ingest as ingest_api
from backend.app.core.config import Settings
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Incident,
    IncidentEvent,
    Location,
    Operator,
    Rule,
    RuleEvaluation,
    utc_now,
)
from backend.app.db.session import create_session_factory, get_db
from backend.app.main import app
from backend.app.workers import processor


def _seed_env(db_session) -> tuple[Location, Operator, Device, str]:
    now = utc_now()
    loc = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    op = Operator(name="Alice", email="alice@test.local", created_at=now)
    db_session.add_all([loc, op])
    db_session.flush()

    raw_key = generate_api_key()
    dev = Device(
        id="sensor-1",
        name="Sensor 1",
        location_id=loc.id,
        device_type="temperature_sensor",
        api_key_hash=hash_api_key(raw_key),
        status="unknown",
        created_at=now,
        updated_at=now,
    )
    db_session.add(dev)
    db_session.commit()
    return loc, op, dev, raw_key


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


def _ingest_event(client, key: str, device_id: str, event_type: str, payload: dict, occurred_at=None, event_id=None):
    evt_id = event_id or str(uuid.uuid4())
    ts = (occurred_at or utc_now()).isoformat()
    resp = client.post(
        "/api/v1/events",
        headers={"X-Device-Key": key},
        json={
            "events": [
                {
                    "event_id": evt_id,
                    "device_id": device_id,
                    "type": event_type,
                    "occurred_at": ts,
                    "payload": payload,
                }
            ]
        },
    )
    assert resp.status_code == 202, resp.text
    return evt_id, resp.json()


def test_rules_crud_and_offline_rule_saved_not_evaluated_on_events(
    db_session, migrated_test_engine
) -> None:
    _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)

    r_thresh = client.post(
        "/api/v1/rules",
        json={
            "name": "High Temp",
            "rule_type": "threshold",
            "severity": "high",
            "metric_key": "temperature",
            "operator": "gt",
            "threshold_value": 70,
        },
    )
    assert r_thresh.status_code == 201
    thresh_id = r_thresh.json()["id"]

    r_evt = client.post(
        "/api/v1/rules",
        json={
            "name": "Error Event",
            "rule_type": "event_type",
            "severity": "critical",
            "event_type": "error",
        },
    )
    assert r_evt.status_code == 201

    r_off = client.post(
        "/api/v1/rules",
        json={
            "name": "Offline 2m",
            "rule_type": "offline",
            "severity": "medium",
            "offline_after_seconds": 120,
        },
    )
    assert r_off.status_code == 201
    off_id = r_off.json()["id"]

    # Edit rule.
    r_patch = client.patch(f"/api/v1/rules/{thresh_id}", json={"threshold_value": 75.5})
    assert r_patch.status_code == 200
    assert r_patch.json()["threshold_value"] == 75.5

    # Disable and enable rule.
    r_dis = client.post(f"/api/v1/rules/{thresh_id}/disable")
    assert r_dis.status_code == 200 and r_dis.json()["enabled"] is False
    r_en = client.post(f"/api/v1/rules/{thresh_id}/enable")
    assert r_en.status_code == 200 and r_en.json()["enabled"] is True

    all_rules = client.get("/api/v1/rules").json()
    assert len(all_rules) == 3

    # Invalid threshold rule without metric_key rejected.
    bad = client.post(
        "/api/v1/rules",
        json={"name": "Bad", "rule_type": "threshold", "operator": "gt"},
    )
    assert bad.status_code == 422

    # Ingest one normal reading and process it: offline rule must NOT be evaluated by processor.
    with factory() as s:
        dev = s.get(Device, "sensor-1")
        assert dev is not None
        raw_key = generate_api_key()
        dev.api_key_hash = hash_api_key(raw_key)
        s.commit()

    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 25.0})
    assert processor.process_next_event(factory, Settings()) == "processed"

    with factory() as s:
        evals = s.scalars(select(RuleEvaluation)).all()
        assert {e.rule_id for e in evals} == {thresh_id, r_evt.json()["id"]}
        assert off_id not in {e.rule_id for e in evals}
        actions = {
            a.action for a in s.scalars(select(ActivityLog).where(ActivityLog.category == "rule")).all()
        }
        assert {"rule.created", "rule.updated", "rule.disabled", "rule.enabled"}.issubset(actions)


def test_threshold_and_event_type_match_and_non_match_with_reasons(
    db_session, migrated_test_engine
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings()

    thresh_rule = client.post(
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
    evt_rule = client.post(
        "/api/v1/rules",
        json={
            "name": "Pump Error",
            "rule_type": "event_type",
            "severity": "critical",
            "event_type": "error",
        },
    ).json()

    # Non-matching numeric, missing metric, boolean metric, matching threshold, matching event_type.
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 50})
    _ingest_event(client, raw_key, "sensor-1", "reading", {"humidity": 40})
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": True})
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 88.2})
    _ingest_event(client, raw_key, "sensor-1", "error", {"code": "E42"})

    for _ in range(5):
        assert processor.process_next_event(factory, settings) == "processed"
    assert processor.process_next_event(factory, settings) == "idle"

    with factory() as s:
        events = s.scalars(select(Event).order_by(Event.id.asc())).all()
        assert all(e.status == "done" and e.processed_at is not None for e in events)

        # Check threshold reasons across events.
        t_evals = s.scalars(
            select(RuleEvaluation)
            .where(RuleEvaluation.rule_id == thresh_rule["id"])
            .order_by(RuleEvaluation.event_id.asc())
        ).all()
        assert [e.outcome for e in t_evals] == [
            "not_matched",
            "not_matched",
            "not_matched",
            "matched",
            "not_matched",
        ]
        assert "did not satisfy" in t_evals[0].reason
        assert "missing" in t_evals[1].reason
        assert "not numeric" in t_evals[2].reason
        assert "satisfied" in t_evals[3].reason

        e_evals = s.scalars(
            select(RuleEvaluation)
            .where(RuleEvaluation.rule_id == evt_rule["id"])
            .order_by(RuleEvaluation.event_id.asc())
        ).all()
        assert [e.outcome for e in e_evals] == [
            "not_matched",
            "not_matched",
            "not_matched",
            "not_matched",
            "matched",
        ]
        assert "matched 'error'" in e_evals[4].reason

        # One incident for each rule.
        incs = s.scalars(select(Incident).order_by(Incident.id.asc())).all()
        assert len(incs) == 2


def test_repeat_events_deduplicate_into_single_incident_and_resolve_reopens(
    db_session, migrated_test_engine
) -> None:
    _, op, _, raw_key = _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings()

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

    base = utc_now() - timedelta(minutes=5)
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 80}, occurred_at=base)
    _ingest_event(
        client, raw_key, "sensor-1", "reading", {"temperature": 85}, occurred_at=base + timedelta(seconds=10)
    )
    assert processor.process_next_event(factory, settings) == "processed"
    assert processor.process_next_event(factory, settings) == "processed"

    incs = client.get("/api/v1/incidents").json()
    assert len(incs) == 1
    inc_id = incs[0]["id"]
    assert incs[0]["occurrence_count"] == 2

    detail = client.get(f"/api/v1/incidents/{inc_id}").json()
    assert [e["link_reason"] for e in detail["events"]] == ["opened", "repeat"]
    assert {ev["outcome"] for ev in detail["evaluations"]} == {"matched", "suppressed"}

    # Acknowledge then resolve.
    ack = client.post(f"/api/v1/incidents/{inc_id}/acknowledge", json={"operator_id": op.id})
    assert ack.status_code == 200 and ack.json()["status"] == "acknowledged"
    res = client.post(f"/api/v1/incidents/{inc_id}/resolve", json={"operator_id": op.id})
    assert res.status_code == 200 and res.json()["status"] == "resolved"

    # A new event after resolve opens a brand-new incident.
    _ingest_event(
        client, raw_key, "sensor-1", "reading", {"temperature": 90}, occurred_at=utc_now()
    )
    assert processor.process_next_event(factory, settings) == "processed"
    incs_after = client.get("/api/v1/incidents").json()
    assert len(incs_after) == 2
    assert any(i["status"] == "open" and i["rule_id"] == rule["id"] for i in incs_after)


def test_two_workers_at_once_skip_locked_and_dedup_open_key(
    db_session, migrated_test_engine
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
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

    base = utc_now() - timedelta(minutes=2)
    for i in range(6):
        _ingest_event(
            client,
            raw_key,
            "sensor-1",
            "reading",
            {"temperature": 80 + i},
            occurred_at=base + timedelta(seconds=i),
        )

    def _drain(_):
        count = 0
        while processor.process_next_event(factory, settings) == "processed":
            count += 1
        return count

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_drain, range(2)))

    assert sum(results) == 6
    with factory() as s:
        events = s.scalars(select(Event)).all()
        assert len(events) == 6 and all(e.status == "done" for e in events)
        incs = s.scalars(select(Incident)).all()
        assert len(incs) == 1
        assert incs[0].occurrence_count == 6
        evals = s.scalars(select(RuleEvaluation)).all()
        assert len(evals) == 6


def test_crash_before_commit_rolls_back_everything(db_session, migrated_test_engine) -> None:
    _, _, _, raw_key = _seed_env(db_session)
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
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 95})

    def _crash(_event):
        raise SystemExit("simulated hard crash before commit")

    with pytest.raises(SystemExit):
        processor.process_next_event(factory, settings, before_commit_hook=_crash)

    # Nothing persisted and attempt_count stays 0.
    with factory() as s:
        evt = s.scalar(select(Event))
        assert evt is not None and evt.status == "pending" and evt.attempt_count == 0
        assert s.scalars(select(Incident)).all() == []
        assert s.scalars(select(RuleEvaluation)).all() == []

    # Recovery run processes cleanly.
    assert processor.process_next_event(factory, settings) == "processed"
    with factory() as s:
        evt = s.scalar(select(Event))
        assert evt is not None and evt.status == "done"
        assert len(s.scalars(select(Incident)).all()) == 1


def test_failure_to_dead_and_manual_retry(db_session, migrated_test_engine) -> None:
    _, _, _, raw_key = _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings(event_max_attempts=5, event_retry_base_seconds=2.0)

    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 20})

    def _boom(_event):
        raise RuntimeError("boom during processing")

    for expected_attempt in range(1, 5):
        outcome = processor.process_next_event(factory, settings, before_commit_hook=_boom)
        assert outcome == "retrying"
        with factory() as s:
            evt = s.scalar(select(Event))
            assert evt is not None
            assert evt.status == "pending"
            assert evt.attempt_count == expected_attempt
            assert evt.next_retry_at is not None
            # Make immediately eligible for next retry in the test.
            evt.next_retry_at = utc_now() - timedelta(seconds=1)
            s.commit()

    assert processor.process_next_event(factory, settings, before_commit_hook=_boom) == "dead"

    dead_list = client.get("/api/v1/events/dead").json()
    assert len(dead_list) == 1
    evt_pk = dead_list[0]["id"]
    assert dead_list[0]["attempt_count"] == 5
    assert "boom during processing" in dead_list[0]["last_error"]

    # Manual retry resets to pending and clears error/attempts.
    retried = client.post(f"/api/v1/events/{evt_pk}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"
    assert retried.json()["attempt_count"] == 0

    # Retry on non-dead event returns 409.
    assert client.post(f"/api/v1/events/{evt_pk}/retry").status_code == 409

    assert processor.process_next_event(factory, settings) == "processed"
    assert client.get("/api/v1/events/dead").json() == []


def test_deadlock_retries_without_counting_attempt_or_failing_ingest(
    db_session, migrated_test_engine, monkeypatch
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings()

    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 25})

    calls = {"n": 0}

    def _deadlock_once(_event):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("UPDATE", {}, Exception(1213, "Deadlock found"))

    orig_err = OperationalError("UPDATE", {}, Exception())
    orig_err.orig = type("_O", (), {"args": (1213, "Deadlock found")})()

    def _real_deadlock(_event):
        calls["n"] += 1
        if calls["n"] == 1:
            raise orig_err

    calls["n"] = 0
    assert processor.process_next_event(factory, settings, before_commit_hook=_real_deadlock) == "processed"
    assert calls["n"] == 2
    with factory() as s:
        evt = s.scalar(select(Event))
        assert evt is not None and evt.status == "done" and evt.attempt_count == 0

    # Ingestion side retries errno 1213 cleanly too.
    orig_ingest = ingest_api.IngestionService.ingest_batch
    ingest_calls = {"n": 0}

    def _flaky_ingest(self, *args, **kwargs):
        ingest_calls["n"] += 1
        if ingest_calls["n"] == 1:
            raise orig_err
        return orig_ingest(self, *args, **kwargs)

    monkeypatch.setattr(ingest_api.IngestionService, "ingest_batch", _flaky_ingest)
    _, res = _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 26})
    assert ingest_calls["n"] == 2
    assert res["accepted"] == 1


def test_duplicate_replay_while_original_event_is_locked_by_worker(
    db_session, migrated_test_engine
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
    client, factory = _make_client(migrated_test_engine)
    settings = Settings()

    evt_id, _ = _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 33})

    locked = threading.Event()
    release = threading.Event()

    def _hold_lock(_event):
        locked.set()
        assert release.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(processor.process_next_event, factory, settings, _hold_lock)
        assert locked.wait(timeout=5)

        # Replay duplicate while worker holds row lock on the original event.
        replay = client.post(
            "/api/v1/events",
            headers={"X-Device-Key": raw_key},
            json={
                "events": [
                    {
                        "event_id": evt_id,
                        "device_id": "sensor-1",
                        "type": "reading",
                        "occurred_at": utc_now().isoformat(),
                        "payload": {"temperature": 33},
                    }
                ]
            },
        )
        assert replay.status_code == 202
        assert replay.json()["duplicate"] == 1
        assert replay.json()["accepted"] == 0

        release.set()
        assert fut.result(timeout=5) == "processed"


def test_simultaneous_acknowledge_and_resolve(db_session, migrated_test_engine) -> None:
    _, op, _, raw_key = _seed_env(db_session)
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
    _ingest_event(client, raw_key, "sensor-1", "reading", {"temperature": 85})
    assert processor.process_next_event(factory, settings) == "processed"
    inc_id = client.get("/api/v1/incidents").json()[0]["id"]

    def _ack(_):
        with TestClient(app) as c:
            return c.post(f"/api/v1/incidents/{inc_id}/acknowledge", json={"operator_id": op.id})

    def _resolve(_):
        with TestClient(app) as c:
            return c.post(f"/api/v1/incidents/{inc_id}/resolve", json={"operator_id": op.id})

    with ThreadPoolExecutor(max_workers=2) as pool:
        ack_resps = list(pool.map(_ack, range(2)))
    assert sorted(r.status_code for r in ack_resps) == [200, 409]

    with ThreadPoolExecutor(max_workers=2) as pool:
        res_resps = list(pool.map(_resolve, range(2)))
    assert sorted(r.status_code for r in res_resps) == [200, 409]

    with factory() as s:
        inc = s.get(Incident, inc_id)
        assert inc is not None
        assert inc.status == "resolved"
        assert inc.open_key is None


def test_both_late_event_cases(db_session, migrated_test_engine) -> None:
    _, _, _, raw_key = _seed_env(db_session)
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
    # Two resolved incidents: earlier (resolved at now-20m) and later (resolved at now-5m).
    with factory() as s:
        inc_early = Incident(
            rule_id=rule["id"],
            device_id="sensor-1",
            status="resolved",
            severity="high",
            title="Early resolved",
            summary="Early",
            open_key=None,
            occurrence_count=1,
            first_event_at=now - timedelta(minutes=30),
            last_event_at=now - timedelta(minutes=25),
            opened_at=now - timedelta(minutes=30),
            resolved_at=now - timedelta(minutes=20),
            updated_at=now - timedelta(minutes=20),
        )
        inc_later = Incident(
            rule_id=rule["id"],
            device_id="sensor-1",
            status="resolved",
            severity="high",
            title="Later resolved",
            summary="Later",
            open_key=None,
            occurrence_count=1,
            first_event_at=now - timedelta(minutes=10),
            last_event_at=now - timedelta(minutes=8),
            opened_at=now - timedelta(minutes=10),
            resolved_at=now - timedelta(minutes=5),
            updated_at=now - timedelta(minutes=5),
        )
        s.add_all([inc_early, inc_later])
        s.commit()
        early_id, later_id = inc_early.id, inc_later.id

    # Case 1: Late event within 1h window before inc_early.first_event_at -> attaches to earliest covering (inc_early).
    _ingest_event(
        client,
        raw_key,
        "sensor-1",
        "reading",
        {"temperature": 81},
        occurred_at=now - timedelta(minutes=45),
    )
    # Case 2: Very old event (> 1h before inc_early.first_event_at) -> separate historical resolved incident.
    old_ts = now - timedelta(hours=3)
    _ingest_event(
        client,
        raw_key,
        "sensor-1",
        "reading",
        {"temperature": 99},
        occurred_at=old_ts,
    )

    assert processor.process_next_event(factory, settings) == "processed"
    assert processor.process_next_event(factory, settings) == "processed"

    with factory() as s:
        e_inc = s.get(Incident, early_id)
        l_inc = s.get(Incident, later_id)
        assert e_inc is not None and l_inc is not None
        assert e_inc.status == "resolved"
        assert e_inc.occurrence_count == 2
        assert l_inc.occurrence_count == 1  # untouched

        all_incs = s.scalars(select(Incident).order_by(Incident.id.asc())).all()
        assert len(all_incs) == 3
        hist = all_incs[-1]
        assert hist.status == "resolved"
        assert hist.open_key is None
        assert hist.title.startswith("[Historical]")
        assert hist.first_event_at == old_ts
        assert hist.resolved_at == old_ts

        links = s.scalars(select(IncidentEvent)).all()
        assert {l.incident_id: l.link_reason for l in links} == {
            early_id: "late_event",
            hist.id: "late_event",
        }
        assert (
            s.scalar(
                select(ActivityLog).where(ActivityLog.action == "incident.historical_recorded")
            )
            is not None
        )


def test_many_old_events_share_one_historical_incident_and_do_not_steal_real_late_events(
    db_session, migrated_test_engine
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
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
        # Two real resolved incidents: one old real outage (T-5h..T-4h) and one recent (T-30m..T-20m).
        real_old = Incident(
            rule_id=rule["id"],
            device_id="sensor-1",
            status="resolved",
            severity="high",
            title="Real earlier outage",
            summary="Earlier",
            open_key=None,
            occurrence_count=1,
            first_event_at=now - timedelta(hours=5),
            last_event_at=now - timedelta(hours=4, minutes=30),
            opened_at=now - timedelta(hours=5),
            resolved_at=now - timedelta(hours=4),
            updated_at=now - timedelta(hours=4),
        )
        real_recent = Incident(
            rule_id=rule["id"],
            device_id="sensor-1",
            status="resolved",
            severity="high",
            title="Real recent outage",
            summary="Recent",
            open_key=None,
            occurrence_count=1,
            first_event_at=now - timedelta(minutes=30),
            last_event_at=now - timedelta(minutes=25),
            opened_at=now - timedelta(minutes=30),
            resolved_at=now - timedelta(minutes=20),
            updated_at=now - timedelta(minutes=20),
        )
        s.add_all([real_old, real_recent])
        s.commit()
        real_old_id = real_old.id
        real_recent_id = real_recent.id

    # Send 5 very old events in ascending order between T-3h and T-2h20m (outside both real windows).
    for i in range(5):
        _ingest_event(
            client,
            raw_key,
            "sensor-1",
            "reading",
            {"temperature": 90 + i},
            occurred_at=now - timedelta(hours=3) + timedelta(minutes=i * 10),
        )
    for _ in range(5):
        assert processor.process_next_event(factory, settings) == "processed"

    with factory() as s:
        hists = s.scalars(
            select(Incident).where(Incident.title.like("[Historical] %"))
        ).all()
        assert len(hists) == 1
        hist = hists[0]
        assert hist.occurrence_count == 5
        assert hist.open_key is None
        assert hist.status == "resolved"
        assert s.get(Incident, real_old_id).occurrence_count == 1
        assert s.get(Incident, real_recent_id).occurrence_count == 1

    # Later, a genuine late event belonging to real_old (T-4h40m) must NOT be stolen by the
    # historical incident — it must attach to real_old because historical incidents are excluded.
    _ingest_event(
        client,
        raw_key,
        "sensor-1",
        "reading",
        {"temperature": 88},
        occurred_at=now - timedelta(hours=4, minutes=40),
    )
    assert processor.process_next_event(factory, settings) == "processed"

    with factory() as s:
        assert s.get(Incident, real_old_id).occurrence_count == 2
        assert s.get(Incident, real_recent_id).occurrence_count == 1
        hists = s.scalars(
            select(Incident).where(Incident.title.like("[Historical] %"))
        ).all()
        assert len(hists) == 1
        assert hists[0].occurrence_count == 5


def test_ingestion_and_workers_same_device_under_concurrent_load(
    db_session, migrated_test_engine
) -> None:
    _, _, _, raw_key = _seed_env(db_session)
    factory = create_session_factory(migrated_test_engine)
    settings = Settings()

    def _override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    with TestClient(app) as c:
        c.post(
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

    total_events = 30
    done_ingesting = threading.Event()
    base = utc_now() - timedelta(minutes=5)

    def _ingest_load(sender_idx: int) -> int:
        accepted = 0
        with TestClient(app) as c:
            for i in range(total_events // 2):
                resp = c.post(
                    "/api/v1/events",
                    headers={"X-Device-Key": raw_key},
                    json={
                        "events": [
                            {
                                "event_id": str(uuid.uuid4()),
                                "device_id": "sensor-1",
                                "type": "reading",
                                "occurred_at": (
                                    base + timedelta(seconds=sender_idx * 100 + i)
                                ).isoformat(),
                                "payload": {"temperature": 80 + i},
                            }
                        ]
                    },
                )
                assert resp.status_code == 202, resp.text
                accepted += resp.json()["accepted"]
        return accepted

    import time as _time

    deadline = _time.monotonic() + 25.0

    def _worker_load() -> int:
        processed = 0
        while _time.monotonic() < deadline:
            outcome = processor.process_next_event(factory, settings)
            if outcome == "processed":
                processed += 1
            elif done_ingesting.is_set() and outcome == "idle":
                break
        return processed

    with ThreadPoolExecutor(max_workers=4) as pool:
        ingest_futs = [pool.submit(_ingest_load, idx) for idx in range(2)]
        worker_futs = [pool.submit(_worker_load) for _ in range(2)]
        try:
            ingested = sum(f.result(timeout=20) for f in ingest_futs)
        finally:
            done_ingesting.set()
        processed = sum(f.result(timeout=20) for f in worker_futs)

    assert ingested == total_events
    assert processed == total_events

    with factory() as s:
        events = s.scalars(select(Event)).all()
        assert len(events) == total_events
        assert all(e.status == "done" for e in events)
        incs = s.scalars(select(Incident)).all()
        assert len(incs) == 1
        assert incs[0].occurrence_count == total_events
