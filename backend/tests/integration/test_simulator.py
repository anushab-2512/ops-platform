"""Integration and unit tests for the device simulator and test-DB safety guard."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.api import ingest as ingest_api
from backend.app.core.config import Settings
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import Device, Event, Location, RejectedEvent, utc_now
from backend.app.db.session import create_session_factory, get_db
from backend.app.main import app
from backend.tests.conftest import assert_safe_test_database_url
from simulator.buffer import ControlStore
from simulator.client import (
    SimulatorClient,
    make_burst_events,
    make_duplicate_event,
    make_malformed_event,
    make_normal_event,
)


def _seed_device(db_session) -> tuple[str, str]:
    now = utc_now()
    loc = Location(code="warehouse-north", name="Warehouse North", created_at=now)
    db_session.add(loc)
    db_session.flush()
    raw_key = generate_api_key()
    dev = Device(
        id="sensor-sim-01",
        name="Sim Sensor 01",
        location_id=loc.id,
        device_type="temperature_sensor",
        api_key_hash=hash_api_key(raw_key),
        status="unknown",
        created_at=now,
        updated_at=now,
    )
    db_session.add(dev)
    db_session.commit()
    return dev.id, raw_key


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


def test_refuse_test_db_pointing_to_main_db() -> None:
    with pytest.raises(RuntimeError, match="same database"):
        assert_safe_test_database_url(
            "mysql+pymysql://root:pw@127.0.0.1:3306/ops_platform?charset=utf8mb4",
            "mysql+pymysql://root:pw@localhost:3306/ops_platform?charset=utf8mb4",
        )
    # Different database name is allowed.
    assert_safe_test_database_url(
        "mysql+pymysql://root:pw@127.0.0.1:3306/ops_platform_test?charset=utf8mb4",
        "mysql+pymysql://root:pw@127.0.0.1:3306/ops_platform?charset=utf8mb4",
    )


def test_restart_preserves_disk_buffer_and_replays_in_batches(
    db_session, migrated_test_engine, tmp_path: Path
) -> None:
    dev_id, key = _seed_device(db_session)
    client, factory = _make_client(migrated_test_engine)
    buf_dir = tmp_path / "buffer"

    sim_before = SimulatorClient(
        api_url="http://testserver",
        device_keys={dev_id: key},
        buffer_dir=buf_dir,
        batch_size=2,
    )
    events = [make_normal_event(dev_id) for _ in range(5)]
    sim_before.enqueue(dev_id, events)
    assert sim_before.devices[dev_id].buffer.count() == 5

    # Simulate process restart with a brand-new SimulatorClient pointing at the same dir.
    del sim_before
    sim_after = SimulatorClient(
        api_url="http://testserver",
        device_keys={dev_id: key},
        buffer_dir=buf_dir,
        batch_size=2,
    )
    assert sim_after.devices[dev_id].buffer.count() == 5

    r1 = sim_after.flush_device(dev_id, http_client=client)
    assert r1.status == "ok" and r1.accepted == 2 and r1.remaining_buffered == 3
    r2 = sim_after.flush_device(dev_id, http_client=client)
    assert r2.status == "ok" and r2.accepted == 2 and r2.remaining_buffered == 1
    r3 = sim_after.flush_device(dev_id, http_client=client)
    assert r3.status == "ok" and r3.accepted == 1 and r3.remaining_buffered == 0

    with factory() as s:
        assert len(s.scalars(select(Event)).all()) == 5


def test_offline_control_buffer_reconnect_duplicate_burst_and_malformed(
    db_session, migrated_test_engine, tmp_path: Path
) -> None:
    dev_id, key = _seed_device(db_session)
    client, factory = _make_client(migrated_test_engine)
    buf_dir = tmp_path / "buffer"
    control = ControlStore(buf_dir)
    sim = SimulatorClient(
        api_url="http://testserver",
        device_keys={dev_id: key},
        buffer_dir=buf_dir,
        batch_size=20,
    )

    # Put device offline and buffer a burst (with out-of-order timestamps) + malformed event.
    control.set_mode([dev_id], "offline")
    assert control.get_mode(dev_id) == "offline"
    burst = make_burst_events(dev_id, count=5)
    ts_list = [datetime.fromisoformat(e["occurred_at"]) for e in burst]
    assert ts_list[0] > ts_list[1], "burst must contain out-of-order timestamps"
    sim.enqueue(dev_id, burst + [make_malformed_event(dev_id)])

    # Still nothing in MySQL while offline.
    with factory() as s:
        assert s.scalars(select(Event)).all() == []

    # Reconnect and flush: 5 accepted, 1 rejected (logged and NOT retried forever).
    control.set_mode([dev_id], "normal")
    res = sim.flush_device(dev_id, http_client=client)
    assert res.status == "ok"
    assert res.accepted == 5
    assert res.rejected == 1
    assert res.remaining_buffered == 0

    rej_log = buf_dir / "rejected.log"
    assert rej_log.exists()
    rej_lines = [json.loads(line) for line in rej_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(rej_lines) == 1 and rej_lines[0]["device_id"] == dev_id

    # Duplicate event replays last accepted event_id -> duplicate ack and buffer cleared.
    dup = make_duplicate_event(sim.devices[dev_id].buffer, dev_id)
    sim.enqueue(dev_id, [dup])
    res_dup = sim.flush_device(dev_id, http_client=client)
    assert res_dup.status == "ok" and res_dup.duplicate == 1 and res_dup.remaining_buffered == 0

    with factory() as s:
        assert len(s.scalars(select(Event)).all()) == 5
        assert len(s.scalars(select(RejectedEvent)).all()) == 1


def test_simulator_obeys_429_retry_after(
    db_session, migrated_test_engine, monkeypatch, tmp_path: Path
) -> None:
    dev_id, key = _seed_device(db_session)
    client, factory = _make_client(migrated_test_engine)
    monkeypatch.setattr(
        ingest_api,
        "get_settings",
        lambda: Settings(max_pending_backlog=1, backlog_retry_after_seconds=6),
    )

    buf_dir = tmp_path / "buffer"
    sim = SimulatorClient(
        api_url="http://testserver",
        device_keys={dev_id: key},
        buffer_dir=buf_dir,
        batch_size=1,
    )
    sim.enqueue(dev_id, [make_normal_event(dev_id), make_normal_event(dev_id)])

    # First event accepted (backlog becomes 1 == limit).
    r1 = sim.flush_device(dev_id, http_client=client, now_monotonic=100.0)
    assert r1.status == "ok" and r1.accepted == 1 and r1.remaining_buffered == 1

    # Second event receives 429 Retry-After=6; kept on disk and enters backoff.
    r2 = sim.flush_device(dev_id, http_client=client, now_monotonic=101.0)
    assert r2.status == "rate_limited"
    assert r2.retry_after_seconds == 6.0
    assert r2.remaining_buffered == 1

    # Before Retry-After expires -> simulator refuses to hit server.
    r_wait = sim.flush_device(dev_id, http_client=client, now_monotonic=105.0)
    assert r_wait.status == "backoff" and r_wait.remaining_buffered == 1

    # Once backlog clears and Retry-After expires -> event delivers cleanly.
    with factory() as s:
        for ev in s.scalars(select(Event)).all():
            ev.status = "done"
        s.commit()

    r3 = sim.flush_device(dev_id, http_client=client, now_monotonic=107.1)
    assert r3.status == "ok" and r3.accepted == 1 and r3.remaining_buffered == 0


def test_simulator_keeps_buffer_when_server_down_or_503_then_recovers(
    db_session, migrated_test_engine, tmp_path: Path
) -> None:
    dev_id, key = _seed_device(db_session)
    client, factory = _make_client(migrated_test_engine)
    buf_dir = tmp_path / "buffer"
    sim = SimulatorClient(
        api_url="http://testserver",
        device_keys={dev_id: key},
        buffer_dir=buf_dir,
        retry_base_seconds=2.0,
    )
    sim.enqueue(dev_id, [make_normal_event(dev_id), make_normal_event(dev_id)])

    class _DownClient:
        def post(self, *args, **kwargs):
            raise httpx.ConnectError("connection refused")

    class _503Client:
        def post(self, *args, **kwargs):
            return httpx.Response(503, json={"detail": "Database unavailable"})

    # Connection error keeps buffer and backs off 2s.
    r_conn = sim.flush_device(dev_id, http_client=_DownClient(), now_monotonic=10.0)
    assert r_conn.status == "connection_error"
    assert r_conn.retry_after_seconds == 2.0
    assert r_conn.remaining_buffered == 2

    # 503 keeps buffer and doubles backoff to 4s.
    r_503 = sim.flush_device(dev_id, http_client=_503Client(), now_monotonic=12.5)
    assert r_503.status == "server_unavailable"
    assert r_503.retry_after_seconds == 4.0
    assert r_503.remaining_buffered == 2

    # Server recovers after backoff -> both buffered events deliver.
    r_ok = sim.flush_device(dev_id, http_client=client, now_monotonic=17.0)
    assert r_ok.status == "ok" and r_ok.accepted == 2 and r_ok.remaining_buffered == 0

    with factory() as s:
        assert len(s.scalars(select(Event)).all()) == 2


def test_concurrent_cli_commands_do_not_overwrite_each_other(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    buf_dir = tmp_path / "buffer"

    def _enqueue(i: int) -> None:
        store = ControlStore(buf_dir)
        store.enqueue_command("spike" if i % 2 == 0 else "burst", [f"dev-{i}"], count=i + 1)
        store.set_mode([f"dev-{i}"], "offline" if i % 2 == 0 else "normal")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_enqueue, range(20)))

    reader = ControlStore(buf_dir)
    cmds = reader.pop_commands()
    assert len(cmds) == 20
    seen_devs = {c["device_ids"][0] for c in cmds}
    assert seen_devs == {f"dev-{i}" for i in range(20)}
    for i in range(20):
        assert reader.get_mode(f"dev-{i}") == ("offline" if i % 2 == 0 else "normal")
    # Second pop returns empty.
    assert reader.pop_commands() == []
